"""Output normalization for Kakao Keyword Ads report metrics.

The report API nests metrics under a `metrics` object and dimension values under
`dimensions`. We attach clear aliases alongside the raw metric keys so the LLM
reads them unambiguously; `metric-glossary` resource reads from this table.

BASIC group fields are **live-confirmed** (imp/click/spending/ctr). Other groups
(ADDITION / PIXEL_SDK_CONVERSION) are best-effort until seen live.
"""

from __future__ import annotations

from typing import Any

# raw field -> (clear alias, human description).
# ✅ = confirmed against a live keyword-ad BASIC report response.
METRIC_GLOSSARY: dict[str, tuple[str, str]] = {
    "imp": ("impressions", "노출수"),  # ✅
    "click": ("clicks", "클릭수"),  # ✅
    "ctr": ("ctr_pct", "클릭률 (%)"),  # ✅
    "spending": ("cost", "광고 지출/비용 (KRW)"),  # ✅ (지출 필드명은 spending)
    "cpc": ("cpc", "평균 클릭당 비용 (KRW)"),
    "cpm": ("cpm", "1000회 노출당 비용 (KRW)"),
    "conv": ("conversions", "전환수 (합계)"),
    "convValue": ("conversion_value", "전환 매출액 (KRW)"),
    "roas": ("roas_pct", "ROAS (%)"),
    # PIXEL_SDK_CONVERSION / ADDITION 그룹의 필드명은 라이브 확인 후 확정.
}


def annotate_report_row(row: dict[str, Any]) -> dict[str, Any]:
    """Add clear-alias keys alongside raw metric keys in a report row.

    Kakao often nests metric values under a 'metrics' object and dimension key
    values under a 'dimensions' object; we annotate whichever level carries the
    known metric keys and also flatten a top-level `metrics` dict if present.
    """
    out = dict(row)
    metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else row
    for raw_key, (alias, _desc) in METRIC_GLOSSARY.items():
        if raw_key in metrics and alias not in out:
            out[alias] = metrics[raw_key]
    return out
