"""Render repository documents and their links in Streamlit."""

from pathlib import Path
import re
from urllib.parse import quote, urlsplit

from bond_pricing.demo import ROOT

REPOSITORY = "https://github.com/zhangboyan-kcl/Bond_Pricing_Agent/blob/main"
LINK = re.compile(r"(\[[^\]\n]+\]\()([^\s)]+)(\))")


def repository_document(path):
    path = Path(path)
    text = (ROOT / path).read_text(encoding="utf-8")

    def absolute(match):
        target = urlsplit(match[2])
        if target.scheme or target.netloc or not target.path or target.path.startswith("/"):
            return match[0]
        resolved = (ROOT / path.parent / target.path).resolve()
        if not resolved.is_relative_to(ROOT) or not resolved.is_file():
            return match[0]
        url = f"{REPOSITORY}/{quote(resolved.relative_to(ROOT).as_posix())}"
        if target.fragment:
            url += f"#{target.fragment}"
        return f"{match[1]}{url}{match[3]}"

    return LINK.sub(absolute, text)
