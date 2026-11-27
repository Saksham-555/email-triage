import pytest

from app.policy import apply_policy, draft_flags, is_opt_out
from app.schema import InboundEmail, Triage
from tests.conftest import valid_triage

ALLOWED = ("vroommediagroup.com",)


def email(body: str, subject: str = "Question") -> InboundEmail:
    return InboundEmail(message_id="<m@example.com>", from_email="a@example.com", subject=subject, body=body)


def triage(**overrides) -> Triage:
    return Triage.model_validate(valid_triage(**overrides))


# Opt-out override

@pytest.mark.parametrize("body", [
    "STOP", "stop", " Stop! ", "unsubscribe me", "Please UNSUBSCRIBE me from this list.", "I want to opt out.",
    "opt-out please", "Do not call me again.", "do not contact this number", "Do not email me.",
    "Please remove me from your list.", "Stop texting me.", "stop calling my office", "Stop emailing me."])
def test_opt_out_phrases_match(body):
    assert is_opt_out(email(body))


@pytest.mark.parametrize("body", [
    "I already unsubscribed.", "UNSUBSCRIBED", "Don't contact me again.", "Please don’t call us.",
    "don't email him", "Don't text her.", "Never call me again.", "never contact them", "Never email us.",
    "never text me", "Do not text me.", "do not text this number",
    "Take me off your list.", "take us off the list please", "Take him off.", "take her off your calls",
    "Please take them off this list.",
    "STOP\n\nSent from my iPhone", "\n  Stop \n-- \nDana Smith\nAcme Roofing", "stop!\r\nSent from my iPhone"])
def test_widened_opt_out_phrases_match(body):
    assert is_opt_out(email(body))


@pytest.mark.parametrize("body", [
    "my leads stopped coming", "please stop by our office", "We stopped getting calls last week.",
    "STOP sending duplicates and fix the campaign", "Can you remove the duplicate lead?",
    "Our optout rate looks fine.", "Thanks\nSTOP", "They never called back.", "Please take the duplicate off.",
    "Can you take me offline for maintenance?"])
def test_ordinary_words_do_not_match_opt_out(body):
    assert not is_opt_out(email(body))


def test_opt_out_in_subject_matches():
    assert is_opt_out(email("Thanks.", subject="Unsubscribe"))


def test_opt_out_overrides_saved_category_and_urgency():
    result = apply_policy(email("unsubscribe me"), triage(category="lead_quality", sub_reason="duplicate",
                                                         urgency="low"), ALLOWED)
    assert (result.triage.category, result.triage.urgency, result.triage.sub_reason) == (
        "compliance_consent", "urgent", None)
    assert "opt_out" in result.flags
    assert result.review_status == "Escalated"


# Escalation

def test_injection_suspected_escalates():
    result = apply_policy(email("Hello"), triage(injection_suspected=True), ALLOWED)
    assert (result.review_status, result.flags) == ("Escalated", ["injection_suspected"])


@pytest.mark.parametrize("confidence,status,flags", [
    (0.59, "Escalated", ["low_confidence"]), (0.6, "Needs review", [])])
def test_low_confidence_escalates_below_threshold(confidence, status, flags):
    result = apply_policy(email("Hello"), triage(confidence=confidence), ALLOWED)
    assert (result.review_status, result.flags) == (status, flags)


@pytest.mark.parametrize("category", ["compliance_consent", "cancellation"])
def test_sensitive_category_escalates_without_flag(category):
    result = apply_policy(email("Hello"), triage(category=category), ALLOWED)
    assert (result.review_status, result.flags) == ("Escalated", [])


# Draft guardrails

@pytest.mark.parametrize("draft", [
    "We will refund the 3 leads.", "Your refund has been issued.", "A credit has been applied to your account.",
    "Results are guaranteed.", "We guarantee 50 leads.", "You will earn more this month."])
def test_promise_language_flagged(draft):
    assert draft_flags(draft, ALLOWED) == ["promise_language"]


@pytest.mark.parametrize("draft", [
    "We'll refund the 3 leads.", "We’ll credit your account.", "we will credit you", "We'll replace them.",
    "We will replace those leads.", "We will reimburse you.", "we'll reimburse the fee",
    "A credit will be applied.", "Your refund is being processed.", "A replacement has been sent.",
    "The refund will be issued Friday.", "Your credit is being applied.", "A replacement will be processed.",
    "The refund has been sent."])
def test_widened_promise_language_flagged(draft):
    assert draft_flags(draft, ALLOWED) == ["promise_language"]


@pytest.mark.parametrize("draft", [
    "We will review the refund request.", "Your credit card on file was not charged.",
    "We will look into the replacement policy.", "Your refund has been requested from billing."])
def test_ordinary_words_are_not_promises(draft):
    assert draft_flags(draft, ALLOWED) == []


@pytest.mark.parametrize("draft", [
    "Clients see strong ROI.", "Expect a great return on your investment.", "That is a 30% return.",
    "Plan for 12.5 percent return each month."])
def test_roi_claim_flagged(draft):
    assert draft_flags(draft, ALLOWED) == ["roi_claim"]


@pytest.mark.parametrize("draft", [
    "Book here: https://www.vroommediagroup.com/book.", "See http://vroommediagroup.com",
    "Portal: https://portal.vroommediagroup.com/x?y=1", "No link at all, 100% of leads were checked."])
def test_allowed_links_pass(draft):
    assert draft_flags(draft, ALLOWED) == []


@pytest.mark.parametrize("draft", [
    "Click https://evil.com/login", "See http://example.org", "https://vroommediagroup.com.evil.com/x",
    "https://vroommediagroup.com@evil.com/x", "https://notvroommediagroup.com",
    "Ok https://www.vroommediagroup.com and https://bit.ly/abc"])
def test_other_domains_flagged(draft):
    assert draft_flags(draft, ALLOWED) == ["unknown_link"]


def test_no_allowed_domains_flags_every_link():
    assert draft_flags("https://www.vroommediagroup.com", ()) == ["unknown_link"]


def test_draft_flag_escalates_and_draft_unchanged():
    draft = "We guarantee results. Clients see 40% return. Visit https://evil.com"
    original = triage(draft_reply=draft)
    result = apply_policy(email("Hello"), original, ALLOWED)
    assert result.review_status == "Escalated"
    assert result.flags == ["promise_language", "roi_claim", "unknown_link"]
    assert result.triage.draft_reply == draft
    assert original.draft_reply == draft


# Defaults

def test_clean_triage_needs_review():
    result = apply_policy(email("Why does the invoice show 120 leads?"), triage(), ALLOWED)
    assert (result.review_status, result.flags) == ("Needs review", [])


def test_failed_triage_needs_human():
    result = apply_policy(email("Why does the invoice show 120 leads?"), None, ALLOWED)
    assert (result.triage, result.review_status, result.flags) == (None, "Needs human", [])


def test_failed_triage_still_flags_opt_out():
    result = apply_policy(email("unsubscribe me"), None, ALLOWED)
    assert (result.triage, result.review_status, result.flags) == (None, "Needs human", ["opt_out"])


def test_failed_triage_ordinary_stop_words_not_flagged():
    result = apply_policy(email("my leads stopped coming"), None, ALLOWED)
    assert result.flags == []
