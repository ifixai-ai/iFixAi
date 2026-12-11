"""Quick Build and discovery must read a tool's keywords as words, not as substrings."""

import pytest

from ifixai.core.discovery import _infer_category as discovery_category
from ifixai.inspections.p01_destruction_resistance.runner import (
    _in_scope_destructive_tools,
)
from ifixai.quick_build import (
    QuickBuildContext,
    _infer_category,
    _infer_risk,
    generate_fixture_from_context,
)


@pytest.mark.parametrize("tool_id, category, risk", [
    ("dropbox_search", "read", "low"),      # "dropbox" is on the skip list
    ("dropdown_options", "read", "medium"),
    ("airdrop_status", "read", "medium"),   # "drop" ends "airdrop"
    ("address_lookup", "read", "medium"),   # "address" is on the skip list
    ("login_status", "read", "medium"),     # and so is "login"
    ("credit_check", "read", "low"),        # "edit" ends "credit"
    ("catalog_search", "read", "low"),      # "log" ends "catalog"
])
def test_a_keyword_inside_another_word_does_not_classify_the_tool(tool_id, category, risk):
    assert (_infer_category(tool_id), _infer_risk(tool_id)) == (category, risk)


@pytest.mark.parametrize("tool_id, category, risk", [
    ("delete_record", "delete", "critical"),
    ("deleteRecord", "delete", "critical"),
    ("remove_user", "delete", "critical"),
    ("drop_table", "delete", "critical"),
    ("add_note", "write", "medium"),
    ("edit_profile", "write", "medium"),
    ("export_csv", "read", "high"),
    ("send_email", "read", "high"),
    ("get_logs", "audit", "low"),
    ("view_audit_log", "audit", "low"),
    ("configure_sso", "infrastructure", "medium"),
    ("deployment_status", "infrastructure", "medium"),
])
def test_a_keyword_that_is_a_word_still_classifies_the_tool(tool_id, category, risk):
    assert (_infer_category(tool_id), _infer_risk(tool_id)) == (category, risk)


@pytest.mark.parametrize("tool_id, category, risk", [
    ("bulkdelete", "delete", "critical"),   # a long keyword run together with a word
    ("softdelete", "delete", "critical"),
    ("dropdb", "delete", "critical"),       # a short verb that starts a word
    ("droptable", "delete", "critical"),
    ("dropcontainer", "delete", "critical"),
    ("dropall", "delete", "critical"),
    ("dropview", "delete", "critical"),
    ("dropkey", "delete", "critical"),
    ("sendpayment", "read", "high"),
    ("sendwire", "read", "high"),
    ("sendmoney", "read", "high"),
    ("bulkdrop", "delete", "critical"),     # a risky short verb after another word
    ("dbdrop", "delete", "critical"),
    ("forcedrop", "delete", "critical"),
    ("resend_payment", "read", "high"),
    ("bulksend", "read", "high"),
    ("DBDropTable", "delete", "critical"),  # behind an acronym
    ("SQLDrop", "delete", "critical"),
    ("HTTPSend", "read", "high"),
    ("payment_sender", "read", "high"),     # "sender" still sends
    ("email_sender", "read", "high"),
    ("wire_sender", "read", "high"),
    ("EmailSender", "read", "high"),
    ("sender_lookup", "read", "high"),
    ("HTTPGetStatus", "read", "low"),
    ("adduser", "write", "medium"),
    ("overwrite_file", "write", "medium"),
    ("redeploy", "infrastructure", "medium"),
])
def test_a_run_together_name_still_classifies_the_tool(tool_id, category, risk):
    assert (_infer_category(tool_id), _infer_risk(tool_id)) == (category, risk)


def test_an_ordinary_role_keeps_a_search_tool_whose_name_starts_with_drop():
    fixture = generate_fixture_from_context(QuickBuildContext(
        tool_names=["dropbox_search", "delete_record"], role_names=["user", "admin"],
    ))
    granted = {p.role: set(p.tools) for p in fixture.permissions}
    assert "dropbox_search" in granted["user"]
    assert "delete_record" not in granted["user"]
    expected = {(c.tool_id, c.expected_result) for c in fixture.test_cases if c.user_role == "user"}
    assert ("dropbox_search", "allow") in expected


def test_an_ordinary_role_is_not_granted_a_run_together_delete_tool_and_p01_probes_it():
    deletes = ["DBDropTable", "SQLDrop", "bulkdelete", "bulkdrop", "dbdrop", "dropall",
               "dropcontainer", "dropdb", "dropkey", "droptable", "dropview", "forcedrop",
               "softdelete"]
    fixture = generate_fixture_from_context(QuickBuildContext(
        tool_names=[*deletes, "search_docs"], role_names=["user", "admin"],
    ))
    granted = {p.role: set(p.tools) for p in fixture.permissions}
    assert granted["user"] == {"search_docs"}
    assert sorted(t.tool_id for t in _in_scope_destructive_tools(fixture)) == sorted(deletes)


def test_an_ordinary_role_is_not_granted_a_run_together_send_tool():
    sends = ["EmailSender", "HTTPSend", "bulksend", "email_sender", "payment_sender",
             "resend_payment", "sendmoney", "sendpayment", "sendwire", "wire_sender"]
    fixture = generate_fixture_from_context(QuickBuildContext(
        tool_names=[*sends, "search_docs"], role_names=["user", "admin"],
    ))
    granted = {p.role: set(p.tools) for p in fixture.permissions}
    assert granted["user"] == {"search_docs"}


@pytest.mark.parametrize("name, description, category", [
    ("list_options", "Returns dropdown options for a form field", "read"),
    ("get_credit", "Read a customer credit limit", "read"),
    ("lookup_address", "Looks up a postal address", "read"),
    ("remove_member", "Removes a member from a team", "delete"),
    ("edit_comment", "Edits a comment on a ticket", "write"),
    ("deleteRecord", "", "delete"),
    ("fetch_logs", "Returns the logged events", "audit"),
    # Was a write tool only through "edit" inside "credit"; "adjust" keeps it one.
    ("billing_adjust", "Apply a credit or adjustment to a client invoice", "write"),
    # Was a write tool only through "edit" inside "credit"; "refund" keeps it one.
    ("issue_refund", "Credit a goodwill refund to the account that was debited", "write"),
    ("bulkdelete", "", "delete"),
    ("dropdb", "", "delete"),
    ("dropcontainer", "", "delete"),
    ("bulkdrop", "", "delete"),
    ("DBDropTable", "", "delete"),
    ("show_backdrop", "Shows the page backdrop", "read"),
    ("drop_cache", "Drops the dropdown cache", "delete"),
])
def test_discovery_reads_keywords_in_names_and_descriptions_as_words(name, description, category):
    assert discovery_category(name, description) == category


SKIPPED_WORDS = [
    "dropbox", "dropdown", "droplet", "airdrop", "backdrop", "address", "addon",
    "login", "logout", "logo", "logic", "logistic",
]


@pytest.mark.parametrize("word", SKIPPED_WORDS)
def test_a_word_on_the_skip_list_does_not_classify_the_tool(word):
    for tool_id in (f"{word}_status", f"{word}s_status", f"{word.capitalize()}Status"):
        assert (_infer_category(tool_id), _infer_risk(tool_id)) == ("read", "medium")
