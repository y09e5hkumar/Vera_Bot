"""Submission entry points (challenge-brief §7.1 / §7.4).

    from bot import compose, respond
"""
from vera.compose import compose  # noqa: F401  compose(category, merchant, trigger, customer=None, now=None) -> dict
from vera.store import Store
from vera.reply import handle_reply

_STORE = Store()


def respond(state: dict, merchant_message: str) -> dict:
    """Optional multi-turn handler: state = {conversation_id, merchant_id, customer_id?, from_role?}."""
    return handle_reply(_STORE, {**state, "message": merchant_message})
