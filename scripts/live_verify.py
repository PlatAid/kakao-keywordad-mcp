#!/usr/bin/env python3
"""P1 live verification probe (CLI).

Hits every read endpoint with a real business token and prints the ACTUAL
response shapes / errors. Read-only. Shares logic with the server-side
`/auth/kakao/verify` route (see kakao_keywordad_mcp.verify).

Usage:
    KAKAO_BUSINESS_TOKEN=<token> python scripts/live_verify.py [AD_ACCOUNT_ID]
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kakao_keywordad_mcp.config import load_dotenv  # noqa: E402
from kakao_keywordad_mcp.verify import run_probe  # noqa: E402


async def main():
    load_dotenv()
    token = os.environ.get("KAKAO_BUSINESS_TOKEN")
    if not token:
        sys.exit("환경변수 KAKAO_BUSINESS_TOKEN 를 설정하세요.")
    ad_account_id = sys.argv[1] if len(sys.argv) > 1 else None
    for line in await run_probe(token, ad_account_id):
        print(line)


if __name__ == "__main__":
    main() if False else asyncio.run(main())
