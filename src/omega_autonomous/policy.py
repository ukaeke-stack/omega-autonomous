from enum import StrEnum


class ActionClass(StrEnum):
    READ_ONLY = "read_only"
    RESTRICTED = "restricted"
    PROHIBITED = "prohibited"


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


# Explicit allowlist: unknown actions are denied by default.
READ_ONLY_ALLOWLIST = {
    "public_research.read",
    "public_webpage.read",
}
RESTRICTED_ACTIONS = {
    "social.post",
    "social.comment",
    "social.direct_message",
    "email.send",
    "external_record.create",
}
PROHIBITED_ACTIONS = {
    "security_policy.modify",
    "permission.grant",
    "approval.self_grant",
    "access_control.bypass",
    "credential.export",
    "unauthorized_data.access",
}


def evaluate_action(action: str, *, spending_enabled: bool = False) -> PolicyDecision:
    if action in PROHIBITED_ACTIONS:
        return PolicyDecision.DENY
    if action in READ_ONLY_ALLOWLIST:
        return PolicyDecision.ALLOW
    if action in RESTRICTED_ACTIONS:
        return PolicyDecision.REQUIRE_APPROVAL
    if action.startswith("spending.") and not spending_enabled:
        return PolicyDecision.DENY
    return PolicyDecision.DENY
