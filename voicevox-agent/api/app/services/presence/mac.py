"""MACアドレスの正規化。"""
import re

_MAC_PATTERNS = [
    re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$"),
    re.compile(r"^[0-9A-Fa-f]{2}(-[0-9A-Fa-f]{2}){5}$"),
    re.compile(r"^[0-9A-Fa-f]{12}$"),
]

def normalize_mac(raw: str) -> str | None:
    """コロン/ハイフン区切り・区切りなしを受け付け、aa:bb:cc:dd:ee:ff 形式に正規化する。"""
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not any(p.match(value) for p in _MAC_PATTERNS):
        return None
    digits = re.sub(r"[^0-9A-Fa-f]", "", value).lower()
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))
