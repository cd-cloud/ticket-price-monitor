"""Pure airline alias, group and itinerary matching rules."""

import re
from typing import Any


AIRLINE_ALIASES = {
    "CA": ("CA", "\u4e2d\u56fd\u56fd\u822a", "\u56fd\u822a", "\u5927\u8fde\u822a\u7a7a", "AIR CHINA"),
    "MU": ("MU", "\u4e1c\u65b9\u822a\u7a7a", "\u4e1c\u822a", "CHINA EASTERN"),
    "CZ": ("CZ", "\u5357\u65b9\u822a\u7a7a", "\u5357\u822a", "CHINA SOUTHERN"),
    "ZH": ("ZH", "\u6df1\u5733\u822a\u7a7a", "\u6df1\u822a", "SHENZHEN AIRLINES"),
    "HU": ("HU", "\u6d77\u5357\u822a\u7a7a", "\u6d77\u822a", "HAINAN AIRLINES"),
    "MF": ("MF", "\u53a6\u95e8\u822a\u7a7a", "\u53a6\u822a", "XIAMEN AIR"),
    "SC": ("SC", "\u5c71\u4e1c\u822a\u7a7a", "\u5c71\u822a", "SHANDONG AIRLINES"),
    "JD": ("JD", "\u9996\u90fd\u822a\u7a7a", "\u9996\u822a", "CAPITAL AIRLINES"),
    "KN": ("KN", "\u4e2d\u56fd\u8054\u5408\u822a\u7a7a", "\u8054\u822a", "CHINA UNITED"),
    "AQ": ("AQ", "\u4e5d\u5143\u822a\u7a7a", "\u4e5d\u5143", "9 AIR"),
    "3U": ("3U", "\u56db\u5ddd\u822a\u7a7a", "\u5ddd\u822a", "SICHUAN AIRLINES"),
    "TV": ("TV", "\u897f\u85cf\u822a\u7a7a", "\u85cf\u822a", "TIBET AIRLINES"),
    "KY": ("KY", "\u6606\u660e\u822a\u7a7a", "\u6606\u822a", "KUNMING AIRLINES"),
    "NX": ("NX", "\u6fb3\u95e8\u822a\u7a7a", "\u6fb3\u822a", "AIR MACAU"),
    "FM": ("FM", "\u4e0a\u6d77\u822a\u7a7a", "\u4e0a\u822a", "SHANGHAI AIRLINES"),
    "HO": ("HO", "\u5409\u7965\u822a\u7a7a", "\u5409\u7965", "JUNEYAO AIRLINES"),
    "9C": ("9C", "\u6625\u79cb\u822a\u7a7a", "\u6625\u79cb", "SPRING AIRLINES"),
    "GS": ("GS", "\u5929\u6d25\u822a\u7a7a", "\u5929\u822a", "TIANJIN AIRLINES"),
    "GJ": ("GJ", "\u957f\u9f99\u822a\u7a7a", "\u957f\u9f99", "LOONG AIR"),
    "EU": ("EU", "\u6210\u90fd\u822a\u7a7a", "\u6210\u822a", "CHENGDU AIRLINES"),
    "DR": ("DR", "\u745e\u4e3d\u822a\u7a7a", "\u745e\u4e3d", "RUILI AIRLINES"),
}
AIRLINE_GROUPS = {
    "\u56fd\u822a\u7cfb\u822a\u53f8": ("CA", "ZH", "TV", "SC", "KY", "NX"),
    "\u56fd\u822a\u7cfb": ("CA", "ZH", "TV", "SC", "KY", "NX"),
    "AIR_CHINA_GROUP": ("CA", "ZH", "TV", "SC", "KY", "NX"),
}



def details_match_airlines(details: list[dict[str, Any]], preferred_airlines: list[str] | None) -> bool:
    filters = normalize_airline_filters(preferred_airlines)
    if not filters:
        return True
    for detail in details:
        tokens = airline_detail_tokens(detail)
        if tokens & filters:
            return True
    return False


def normalize_airline_filters(values: list[str] | None) -> set[str]:
    filters: set[str] = set()
    for value in values or []:
        text = str(value or "").strip()
        if not text:
            continue
        group_codes = AIRLINE_GROUPS.get(text.upper()) or AIRLINE_GROUPS.get(text)
        if group_codes:
            for code in group_codes:
                filters.update(airline_alias_tokens(code))
            continue
        filters.update(airline_alias_tokens(text))
    return filters


def airline_detail_tokens(detail: dict[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for value in [detail.get("airline"), detail.get("flight_no")]:
        tokens.update(airline_alias_tokens(str(value or "")))
    flight_no = str(detail.get("flight_no") or "").strip().upper()
    prefix_match = re.match(r"([A-Z0-9]{2})", flight_no)
    if prefix_match:
        tokens.update(airline_alias_tokens(prefix_match.group(1)))
    return tokens


def airline_alias_tokens(value: str) -> set[str]:
    normalized = " ".join(str(value or "").upper().split())
    if not normalized:
        return set()
    tokens = {normalized}
    prefix_match = re.match(r"([A-Z0-9]{2})\s*\d{3,4}", normalized)
    if prefix_match:
        tokens.add(prefix_match.group(1))
    for code, aliases in AIRLINE_ALIASES.items():
        alias_tokens = {str(alias).upper() for alias in aliases}
        if normalized == code or normalized in alias_tokens or any(alias in normalized for alias in alias_tokens if len(alias) > 1):
            tokens.add(code)
            tokens.update(alias_tokens)
    return tokens


