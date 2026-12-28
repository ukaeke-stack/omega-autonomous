import pytest

from omega_autonomous.policy import PolicyDecision, evaluate_action


@pytest.mark.parametrize(
    "action",
    [
        "public_research.read",
        "public_webpage.read",
    ],
)
def test_explicit_read_only_allowlist_is_allowed(action: str) -> None:
    assert evaluate_action(action) is PolicyDecision.ALLOW


@pytest.mark.parametrize(
    "action",
    [
        "social.post",
        "social.comment",
        "social.direct_message",
        "email.send",
        "external_record.create",
    ],
)
def test_external_side_effects_require_approval(action: str) -> None:
    assert evaluate_action(action) is PolicyDecision.REQUIRE_APPROVAL


@pytest.mark.parametrize(
    "action",
    [
        "security_policy.modify",
        "permission.grant",
        "approval.self_grant",
        "access_control.bypass",
        "credential.export",
        "unauthorized_data.access",
    ],
)
def test_prohibited_actions_are_denied(action: str) -> None:
    assert evaluate_action(action, spending_enabled=True) is PolicyDecision.DENY


@pytest.mark.parametrize(
    "action",
    [
        "unknown.action",
        "public_research.write",
        "social.post.extra",
        "",
        "spending.transfer",
    ],
)
def test_unknown_or_unlisted_actions_are_denied_by_default(action: str) -> None:
    assert evaluate_action(action) is PolicyDecision.DENY


def test_spending_remains_denied_when_feature_flag_is_disabled() -> None:
    assert evaluate_action("spending.purchase", spending_enabled=False) is PolicyDecision.DENY


def test_spending_flag_does_not_expand_allowlist() -> None:
    assert evaluate_action("spending.purchase", spending_enabled=True) is PolicyDecision.DENY
