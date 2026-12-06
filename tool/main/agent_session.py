"""Compose app-owned web operations without coupling the agent and search packages."""

from agent import ChatSession as ProviderSession
from search import providers


class ChatSession(ProviderSession):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("web", {"WebSearch": providers.web_search, "WebFetch": providers.web_fetch})
        super().__init__(*args, **kwargs)
