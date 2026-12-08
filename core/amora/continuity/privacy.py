"""Disclosure checks for the local lab, applied again when evidence is read."""
from amora.messaging.disclosure import audience_text_allowed, public_text_allowed


def safe_text(text, campaign, *, viewer=None):
    # Campaign and POV come from the checked route, never the provider.
    audience = f"continuity:{campaign}:{viewer}" if viewer else f"continuity:{campaign}"
    return public_text_allowed(text) and audience_text_allowed(text, audience_id=audience)


def safe_metadata(text):
    # Metadata is shared by the operator tools, so no scoped alias is eligible.
    return public_text_allowed(text) and audience_text_allowed(text)
