"""Presentation of ORACC alphabetic cuneiform. Never infer a missing sign."""
import re
import unicodedata

# ORACC UGA table, in Unicode order. The three aleph spellings are digraphs.
# https://oracc.museum.upenn.edu/doc/help/languages/ugaritic/index.html
_LETTERS = "ʾa b g ḫ d h w z ḥ ṭ y k š l m ḏ n ẓ s ʿ p ṣ q r ṯ ǵ t ʾi ʾu ś".split()
_UNICODE = {letter: chr(0x10380 + i) for i, letter in enumerate(_LETTERS)}
# Keep unsupported combining sequences intact (notably s with macron).
_TOKEN = re.compile(r"(?:ʾ[aiu]|.)[\u0300-\u036f]*", re.DOTALL)


def render(text: str) -> str:
    """Map known letters only, retaining the exact spelling of everything else."""
    return "".join(_UNICODE.get(unicodedata.normalize("NFC", t), t)
                   for t in _TOKEN.findall(text))
