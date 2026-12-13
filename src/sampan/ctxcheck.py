"""How big a conversation an agent may reattach: the limits of an agent-sent restore.

A reattached conversation that already holds hundreds of thousands of tokens costs a lot to resume and is rarely what the
sender wants, so an agent (anything but a person at a terminal) is held to two limits, [tree] soft_ctx and hard_ctx
(250k and 400k by default), whatever [tree] enabled says:

  * above hard_ctx: refused. Only a person reattaches it, with `sampan restore`.
  * above soft_ctx: allowed only when the sender passes context_k, the size in thousands of tokens it looked at, and
    that number is not below what is measured now (rounded up to the thousand).
  * a size that cannot be measured does not refuse a plain `send restore` (a conversation with no readable file is a
    different problem), but never passes a check that wanted a number.

The size is measured again at each check, from the conversation file; the sender's number is only what it claims.
"""
import math

CONTEXT_K = "context_k"  # extra key of a dispatch: the sender's number


def context_tokens(cfg, agent, profile, sid):
    """Context tokens of a conversation (Claude: the last turn's usage; Codex: the rollout's last token count), or None
    when it cannot be read. A stopped conversation does not change, so this is cheap and a number is always current."""
    from .status import _activity
    try:
        return _activity(cfg, agent, profile, sid)[1]
    except Exception:  # noqa: BLE001  an unreadable file is "unknown", never a crash of the send
        return None


def _k(n):
    """A limit in thousands for a message: 250000 → "250", 300500 → "300.5" (never rounded down)."""
    return str(n // 1000) if n % 1000 == 0 else f"{n / 1000:g}"


def need_k(tokens):
    """The number context_k must reach: tokens in thousands, rounded up."""
    return math.ceil(tokens / 1000)


def problem(cfg, tokens, context_k=None, *, ask_number=True, by_person=False):
    """Why a conversation of this many tokens may not be reattached by an agent that passed context_k, or None.
    tokens None (not measurable): None. ask_number False: above soft_ctx is refused whatever the sender passes (the
    reattach of a child in the session tree has no number to give). by_person: a person resends an agent's reattach
    dispatch; there is no number for them to pass, so the text says to reattach it first."""
    if tokens is None:
        return None
    soft, hard = cfg.tree.soft_ctx, cfg.tree.hard_ctx
    need = need_k(tokens)
    if tokens > hard:
        if by_person:
            return f"對方的 context 約 {need}k，超過 {_k(hard)}k：這筆是 agent 送的接回，請先 sampan restore，再重送"
        return f"對方的 context 約 {need}k，超過 {_k(hard)}k：只有人能接回（在終端機 sampan restore）"
    if tokens > soft:
        if by_person:
            return f"對方的 context 約 {need}k，超過 {_k(soft)}k：這筆是 agent 送的接回，請先 sampan restore，再重送"
        if not ask_number:
            return f"對方的 context 約 {need}k，超過 {_k(soft)}k：要由對方的負責人決定，不能由 agent 接回"
        if isinstance(context_k, bool) or not isinstance(context_k, int):
            return (f"對方的 context 約 {need}k，超過 {_k(soft)}k：要接回請帶 context_k（至少 {need}，"
                    f"單位千 tokens），確認過再送")
        if context_k < need:
            return (f"帶的 context_k={context_k} 比對方現在的 context 約 {need}k 低：請重新確認，"
                    f"帶 context_k={need} 以上再送")
    return None


def restore_problem(cfg, row, context_k=None, by_person=False):
    """problem() for a stopped StatusRow (its agent, profile and conversation id), measured now."""
    return problem(cfg, context_tokens(cfg, row.agent, row.profile, row.sid), context_k, by_person=by_person)
