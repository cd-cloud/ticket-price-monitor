from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TailDestination:
    code: str
    name: str
    region: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "name": self.name,
            "region": self.region,
        }


TAIL_DESTINATIONS: tuple[TailDestination, ...] = (
    TailDestination("BJS", "\u5317\u4eac", "domestic"),
    TailDestination("SHA", "\u4e0a\u6d77", "domestic"),
    TailDestination("CAN", "\u5e7f\u5dde", "domestic"),
    TailDestination("SZX", "\u6df1\u5733", "domestic"),
    TailDestination("CTU", "\u6210\u90fd", "domestic"),
    TailDestination("CKG", "\u91cd\u5e86", "domestic"),
    TailDestination("HGH", "\u676d\u5dde", "domestic"),
    TailDestination("NKG", "\u5357\u4eac", "domestic"),
    TailDestination("WUH", "\u6b66\u6c49", "domestic"),
    TailDestination("XIY", "\u897f\u5b89", "domestic"),
    TailDestination("KMG", "\u6606\u660e", "domestic"),
    TailDestination("XMN", "\u53a6\u95e8", "domestic"),
    TailDestination("TAO", "\u9752\u5c9b", "domestic"),
    TailDestination("SYX", "\u4e09\u4e9a", "domestic"),
    TailDestination("URC", "\u4e4c\u9c81\u6728\u9f50", "domestic"),
    TailDestination("HAK", "\u6d77\u53e3", "domestic"),
    TailDestination("CSX", "\u957f\u6c99", "domestic"),
    TailDestination("HRB", "\u54c8\u5c14\u6ee8", "domestic"),
    TailDestination("SHE", "\u6c88\u9633", "domestic"),
    TailDestination("CGO", "\u90d1\u5dde", "domestic"),
    TailDestination("TSN", "\u5929\u6d25", "domestic"),
    TailDestination("DLC", "\u5927\u8fde", "domestic"),
    TailDestination("CGQ", "\u957f\u6625", "domestic"),
    TailDestination("FOC", "\u798f\u5dde", "domestic"),
    TailDestination("TYN", "\u592a\u539f", "domestic"),
    TailDestination("NNG", "\u5357\u5b81", "domestic"),
    TailDestination("KWE", "\u8d35\u9633", "domestic"),
    TailDestination("LHW", "\u5170\u5dde", "domestic"),
    TailDestination("KHN", "\u5357\u660c", "domestic"),
    TailDestination("WNZ", "\u6e29\u5dde", "domestic"),
    TailDestination("YNT", "\u70df\u53f0", "domestic"),
    TailDestination("WEH", "\u5a01\u6d77", "domestic"),
    TailDestination("WUX", "\u65e0\u9521", "domestic"),
    TailDestination("NGB", "\u5b81\u6ce2", "domestic"),
    TailDestination("HFE", "\u5408\u80a5", "domestic"),
    TailDestination("JJN", "\u6cc9\u5dde", "domestic"),
    TailDestination("ZUH", "\u73e0\u6d77", "domestic"),
    TailDestination("BAV", "\u5305\u5934", "domestic"),
    TailDestination("CIH", "\u957f\u6cbb", "domestic"),
    TailDestination("DAT", "\u5927\u540c", "domestic"),
    TailDestination("LXA", "\u62c9\u8428", "domestic"),
    TailDestination("XNN", "\u897f\u5b81", "domestic"),
    TailDestination("INC", "\u94f6\u5ddd", "domestic"),
    TailDestination("ENH", "\u6069\u65bd", "domestic"),
    TailDestination("GYS", "\u5e7f\u5143", "domestic"),
    TailDestination("JMU", "\u4f73\u6728\u65af", "domestic"),
    TailDestination("JZH", "\u4e5d\u5be8\u6c9f", "domestic"),
    TailDestination("YIH", "\u5b9c\u660c", "domestic"),
    TailDestination("KOW", "\u8d63\u5dde", "domestic"),
    TailDestination("LYI", "\u4e34\u6c82", "domestic"),
    TailDestination("LZO", "\u6cf8\u5dde", "domestic"),
    TailDestination("MIG", "\u7ef5\u9633", "domestic"),
    TailDestination("NAO", "\u5357\u5145", "domestic"),
    TailDestination("BPE", "\u79e6\u7687\u5c9b", "domestic"),
    TailDestination("NDG", "\u9f50\u9f50\u54c8\u5c14", "domestic"),
    TailDestination("JUZ", "\u8862\u5dde", "domestic"),
    TailDestination("WDS", "\u5341\u5830", "domestic"),
    TailDestination("TGO", "\u901a\u8fbd", "domestic"),
    TailDestination("HLH", "\u4e4c\u5170\u6d69\u7279", "domestic"),
    TailDestination("CZX", "\u5e38\u5dde", "domestic"),
    TailDestination("NTG", "\u5357\u901a", "domestic"),
    TailDestination("YCU", "\u8fd0\u57ce", "domestic"),
    TailDestination("HET", "\u547c\u548c\u6d69\u7279", "domestic"),
    TailDestination("HLD", "\u6d77\u62c9\u5c14", "domestic"),
    TailDestination("MDG", "\u7261\u4e39\u6c5f", "domestic"),
    TailDestination("KRL", "\u5e93\u5c14\u52d2", "domestic"),
    TailDestination("KRY", "\u514b\u62c9\u739b\u4f9d", "domestic"),
    TailDestination("JHG", "\u897f\u53cc\u7248\u7eb3", "domestic"),
    TailDestination("TCZ", "\u817e\u51b2", "domestic"),
    TailDestination("LJG", "\u4e3d\u6c5f", "domestic"),
    TailDestination("DYG", "\u5f20\u5bb6\u754c", "domestic"),
    TailDestination("XIC", "\u897f\u660c", "domestic"),
    TailDestination("YBP", "\u5b9c\u5bbe", "domestic"),
    TailDestination("YZY", "\u5f20\u6396", "domestic"),
    TailDestination("WMT", "\u9075\u4e49\u8305\u53f0", "domestic"),
    TailDestination("ZHA", "\u6e5b\u6c5f", "domestic"),
    TailDestination("SWA", "\u63ed\u9633", "domestic"),
    TailDestination("HKG", "\u9999\u6e2f", "special_region"),
    TailDestination("MFM", "\u6fb3\u95e8", "special_region"),
    TailDestination("KWL", "桂林", "domestic"),
)


DEFAULT_TAIL_TEST_CODES: tuple[str, ...] = (
    "SHA",
    "CAN",
    "CTU",
    "KMG",
    "XMN",
    "TAO",
    "CKG",
)

ALL_DOMESTIC_TAIL_CODES: tuple[str, ...] = tuple(
    item.code for item in TAIL_DESTINATIONS if item.region == "domestic"
)


AIRLINE_TAIL_DEFAULTS: dict[str, tuple[str, ...]] = {
    "CA": ALL_DOMESTIC_TAIL_CODES,
    "AIR_CHINA_GROUP": ALL_DOMESTIC_TAIL_CODES,
    "CZ": (
        "BJS",
        "CAN",
        "SZX",
        "WUH",
        "CSX",
        "URC",
        "KWE",
        "NNG",
        "HAK",
        "SYX",
        "SHA",
        "CTU",
        "CKG",
        "HGH",
        "XIY",
        "KMG",
        "XMN",
        "CGO",
        "SHE",
        "DLC",
        "HRB",
    ),
    "MU": (
        "BJS",
        "SHA",
        "KMG",
        "XIY",
        "NKG",
        "WUH",
        "HGH",
        "CTU",
        "CKG",
        "CAN",
        "SZX",
        "XMN",
        "TAO",
        "CSX",
        "KHN",
        "NGB",
        "WUX",
        "YNT",
        "TYN",
        "LHW",
        "KWE",
    ),
}


TAIL_CODE_TEXT: dict[str, tuple[str, ...]] = {
    "KWL": ("桂林", "两江", "KWL"),
    "BJS": ("\u5317\u4eac", "\u9996\u90fd", "\u5927\u5174", "PEK", "PKX"),
    "PEK": ("\u5317\u4eac", "\u9996\u90fd", "PEK"),
    "PKX": ("\u5317\u4eac", "\u5927\u5174", "PKX"),
    "SHA": ("\u4e0a\u6d77", "\u8679\u6865", "\u6d66\u4e1c", "SHA", "PVG"),
    "PVG": ("\u4e0a\u6d77", "\u6d66\u4e1c", "PVG"),
    "CAN": ("\u5e7f\u5dde", "\u767d\u4e91", "CAN"),
    "SZX": ("\u6df1\u5733", "\u5b9d\u5b89", "SZX"),
    "CTU": ("\u6210\u90fd", "\u53cc\u6d41", "\u5929\u5e9c", "CTU", "TFU"),
    "TFU": ("\u6210\u90fd", "\u5929\u5e9c", "TFU"),
    "CKG": ("\u91cd\u5e86", "\u6c5f\u5317", "CKG"),
    "HGH": ("\u676d\u5dde", "\u8427\u5c71", "HGH"),
    "NKG": ("\u5357\u4eac", "\u7984\u53e3", "NKG"),
    "WUH": ("\u6b66\u6c49", "\u5929\u6cb3", "WUH"),
    "XIY": ("\u897f\u5b89", "\u54b8\u9633", "XIY"),
    "KMG": ("\u6606\u660e", "\u957f\u6c34", "KMG"),
    "XMN": ("\u53a6\u95e8", "\u9ad8\u5d0e", "XMN"),
    "TAO": ("\u9752\u5c9b", "\u80f6\u4e1c", "\u6d41\u4ead", "TAO"),
    "SYX": ("\u4e09\u4e9a", "\u51e4\u51f0", "SYX"),
    "URC": ("\u4e4c\u9c81\u6728\u9f50", "\u5730\u7a9d\u5821", "URC"),
    "HAK": ("\u6d77\u53e3", "\u7f8e\u5170", "HAK"),
    "CSX": ("\u957f\u6c99", "\u9ec4\u82b1", "CSX"),
    "HRB": ("\u54c8\u5c14\u6ee8", "\u592a\u5e73", "HRB"),
    "SHE": ("\u6c88\u9633", "\u6843\u4ed9", "SHE"),
    "CGO": ("\u90d1\u5dde", "\u65b0\u90d1", "CGO"),
    "TSN": ("\u5929\u6d25", "\u6ee8\u6d77", "TSN"),
    "DLC": ("\u5927\u8fde", "\u5468\u6c34\u5b50", "DLC"),
    "CGQ": ("\u957f\u6625", "\u9f99\u5609", "CGQ"),
    "FOC": ("\u798f\u5dde", "\u957f\u4e50", "FOC"),
    "TYN": ("\u592a\u539f", "\u6b66\u5bbf", "TYN"),
    "NNG": ("\u5357\u5b81", "\u5434\u5729", "NNG"),
    "KWE": ("\u8d35\u9633", "\u9f99\u6d1e\u5821", "KWE"),
    "LHW": ("\u5170\u5dde", "\u4e2d\u5ddd", "LHW"),
    "KHN": ("\u5357\u660c", "\u660c\u5317", "KHN"),
    "WNZ": ("\u6e29\u5dde", "\u9f99\u6e7e", "WNZ"),
    "YNT": ("\u70df\u53f0", "\u84ec\u83b1", "YNT"),
    "WEH": ("\u5a01\u6d77", "\u5927\u6c34\u6cca", "WEH"),
    "WUX": ("\u65e0\u9521", "\u82cf\u5357\u7855\u653e", "WUX"),
    "NGB": ("\u5b81\u6ce2", "\u680e\u793e", "NGB"),
    "HFE": ("\u5408\u80a5", "\u65b0\u6865", "HFE"),
    "JJN": ("\u6cc9\u5dde", "\u664b\u6c5f", "JJN"),
    "ZUH": ("\u73e0\u6d77", "\u91d1\u6e7e", "ZUH"),
    "BAV": ("\u5305\u5934", "\u4e8c\u91cc\u534a", "BAV"),
    "CIH": ("\u957f\u6cbb", "\u738b\u6751", "CIH"),
    "DAT": ("\u5927\u540c", "\u4e91\u5188", "DAT"),
    "LXA": ("\u62c9\u8428", "\u8d21\u560e", "LXA"),
    "XNN": ("\u897f\u5b81", "\u66f9\u5bb6\u5821", "XNN"),
    "INC": ("\u94f6\u5ddd", "\u6cb3\u4e1c", "INC"),
    "ENH": ("\u6069\u65bd", "\u8bb8\u5bb6\u576a", "ENH"),
    "GYS": ("\u5e7f\u5143", "\u76d8\u9f99", "GYS"),
    "JMU": ("\u4f73\u6728\u65af", "\u4e1c\u90ca", "JMU"),
    "JZH": ("\u4e5d\u5be8\u6c9f", "\u9ec4\u9f99", "JZH"),
    "YIH": ("\u5b9c\u660c", "\u4e09\u5ce1", "YIH"),
    "KOW": ("\u8d63\u5dde", "\u9ec4\u91d1", "KOW"),
    "LYI": ("\u4e34\u6c82", "\u542f\u9633", "LYI"),
    "LZO": ("\u6cf8\u5dde", "\u4e91\u9f99", "LZO"),
    "MIG": ("\u7ef5\u9633", "\u5357\u90ca", "MIG"),
    "NAO": ("\u5357\u5145", "\u9ad8\u576a", "NAO"),
    "BPE": ("\u79e6\u7687\u5c9b", "\u5317\u6234\u6cb3", "BPE"),
    "NDG": ("\u9f50\u9f50\u54c8\u5c14", "\u4e09\u5bb6\u5b50", "NDG"),
    "JUZ": ("\u8862\u5dde", "\u5de8\u5316", "JUZ"),
    "WDS": ("\u5341\u5830", "\u6b66\u5f53\u5c71", "WDS"),
    "TGO": ("\u901a\u8fbd", "TGO"),
    "HLH": ("\u4e4c\u5170\u6d69\u7279", "HLH"),
    "CZX": ("\u5e38\u5dde", "\u5954\u725b", "CZX"),
    "NTG": ("\u5357\u901a", "\u5174\u4e1c", "NTG"),
    "YCU": ("\u8fd0\u57ce", "\u5f20\u5b5d", "YCU"),
    "HET": ("\u547c\u548c\u6d69\u7279", "\u767d\u5854", "HET"),
    "HLD": ("\u6d77\u62c9\u5c14", "\u4e1c\u5c71", "HLD"),
    "MDG": ("\u7261\u4e39\u6c5f", "\u6d77\u6d6a", "MDG"),
    "KRL": ("\u5e93\u5c14\u52d2", "KRL"),
    "KRY": ("\u514b\u62c9\u739b\u4f9d", "KRY"),
    "JHG": ("\u897f\u53cc\u7248\u7eb3", "\u560e\u6d12", "JHG"),
    "TCZ": ("\u817e\u51b2", "\u9a7c\u5cf0", "TCZ"),
    "LJG": ("\u4e3d\u6c5f", "\u4e09\u4e49", "LJG"),
    "DYG": ("\u5f20\u5bb6\u754c", "\u8377\u82b1", "DYG"),
    "XIC": ("\u897f\u660c", "\u9752\u5c71", "XIC"),
    "YBP": ("\u5b9c\u5bbe", "\u4e94\u7cae\u6db2", "YBP"),
    "YZY": ("\u5f20\u6396", "\u7518\u5dde", "YZY"),
    "WMT": ("\u9075\u4e49", "\u8305\u53f0", "WMT"),
    "ZHA": ("\u6e5b\u6c5f", "\u5434\u5ddd", "ZHA"),
    "SWA": ("\u63ed\u9633", "\u6f6e\u6c55", "SWA"),
    "HKG": ("\u9999\u6e2f", "\u8d64\u814a\u89d2", "HKG"),
    "MFM": ("\u6fb3\u95e8", "MFM"),
    "TYO": ("\u4e1c\u4eac", "\u6210\u7530", "\u7fbd\u7530", "TYO", "NRT", "HND"),
    "OSA": ("\u5927\u962a", "\u5173\u897f", "\u4f0a\u4e39", "OSA", "KIX", "ITM"),
    "SEL": ("\u9996\u5c14", "\u4ec1\u5ddd", "\u91d1\u6d66", "SEL", "ICN", "GMP"),
    "PUS": ("\u91dc\u5c71", "\u91d1\u6d77", "PUS"),
    "CJU": ("\u6d4e\u5dde", "CJU"),
    "SIN": ("\u65b0\u52a0\u5761", "\u6a1f\u5b9c", "SIN"),
    "BKK": ("\u66fc\u8c37", "\u7d20\u4e07\u90a3\u666e", "\u5eca\u66fc", "BKK", "DMK"),
    "KUL": ("\u5409\u9686\u5761", "KUL"),
    "SGN": ("\u80e1\u5fd7\u660e", "SGN"),
    "HAN": ("\u6cb3\u5185", "HAN"),
    "MNL": ("\u9a6c\u5c3c\u62c9", "MNL"),
    "PAR": ("\u5df4\u9ece", "\u6234\u9ad8\u4e50", "PAR", "CDG"),
    "BCN": ("\u5df4\u585e\u7f57\u90a3", "BCN"),
    "MIL": ("\u7c73\u5170", "MIL"),
    "ATH": ("\u96c5\u5178", "ATH"),
    "ROM": ("\u7f57\u9a6c", "ROM"),
    "MAD": ("\u9a6c\u5fb7\u91cc", "MAD"),
}


def candidate_by_code(code: str) -> TailDestination | None:
    normalized = code.strip().upper()
    return next((item for item in TAIL_DESTINATIONS if item.code == normalized), None)


def default_tail_codes_for_airlines(
    preferred_airlines: list[str] | None,
    candidate_profile: str | None = None,
) -> tuple[str, ...]:
    profile = str(candidate_profile or "").strip().upper()
    if profile in {"ALL_DOMESTIC", "DOMESTIC_ALL", "FULL_DOMESTIC"}:
        return ALL_DOMESTIC_TAIL_CODES
    requested = {str(item or "").strip().upper() for item in preferred_airlines or [] if str(item or "").strip()}
    if not requested:
        return DEFAULT_TAIL_TEST_CODES
    if {"CA", "ZH", "TV", "SC", "KY", "NX"}.issubset(requested) or "AIR_CHINA_GROUP" in requested:
        return AIRLINE_TAIL_DEFAULTS["AIR_CHINA_GROUP"]
    for code in ("CA", "CZ", "MU"):
        if code in requested:
            return AIRLINE_TAIL_DEFAULTS[code]
    return DEFAULT_TAIL_TEST_CODES


def prioritize_tail_codes(codes: list[str], preferred_airlines: list[str] | None) -> list[str]:
    requested = {str(item or "").strip().upper() for item in preferred_airlines or [] if str(item or "").strip()}
    profile_codes: tuple[str, ...] = ()
    if {"CA", "ZH", "TV", "SC", "KY", "NX"}.issubset(requested) or "AIR_CHINA_GROUP" in requested:
        profile_codes = AIRLINE_TAIL_DEFAULTS["AIR_CHINA_GROUP"]
    else:
        for code in ("CA", "CZ", "MU"):
            if code in requested:
                profile_codes = AIRLINE_TAIL_DEFAULTS[code]
                break
    priority = {code: index for index, code in enumerate(profile_codes)}
    return sorted(
        dict.fromkeys(code.strip().upper() for code in codes if code).keys(),
        key=lambda code: (priority.get(code, 999), code),
    )
