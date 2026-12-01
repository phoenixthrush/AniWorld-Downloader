"""Read the current AniWorld markup used by its catalogue and player."""

import re
from html import unescape


def attributes(tag):
    return {
        key.lower(): unescape(double or single)
        for key, double, single in re.findall(
            r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag
        )
    }


def text(html):
    return " ".join(unescape(re.sub(r"<[^>]*>", "", html)).split())


def class_content(html, tag, class_name):
    match = re.search(
        rf"""<{tag}\b[^>]*\sclass=["'][^"']*(?<![\w-]){re.escape(class_name)}(?![\w-])[^"']*["'][^>]*>(.*?)</{tag}>""",
        html,
        re.DOTALL,
    )
    return match[1] if match else ""


def language_flags(html):
    """Yield the legacy flag names used by the episode feed and season badges."""
    for kind, chip in re.findall(
        r'<span\b[^>]*class="lang-chip lang-chip--(dub|sub)"[^>]*>(.*?)</svg>',
        html,
        re.DOTALL,
    ):
        flag = re.search(r"#icon-flag-(german|english)\b", chip)
        if flag:
            yield ("japanese-" if kind == "sub" else "") + flag[1]
