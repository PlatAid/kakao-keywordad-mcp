"""Kakao Keyword Ads MCP — read/analytics-focused MCP server.

Mirrors the architecture of the sibling NaverSearchAds_MCP project. The one
structural difference: Naver signs each request with HMAC, whereas Kakao Keyword Ads
authenticates with an OAuth *business token* (Bearer). So `signing.py` is
replaced by `token_manager.py`, and the reporting layer is synchronous
(rate-limited) rather than an async job orchestrator.
"""

__version__ = "0.1.0"
