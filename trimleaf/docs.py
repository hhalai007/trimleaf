"""Documents on the phone: finding them and spotting what can go."""
from __future__ import annotations

import re
from collections import defaultdict

from .adb import Phone
from .media import Item, extension

TYPES = {
    "PDF": ("pdf",), "Word": ("doc", "docx", "odt", "rtf"), "Spreadsheet": ("xls", "xlsx", "ods", "csv"),
    "Slides": ("ppt", "pptx", "odp"), "Text": ("txt", "md", "log", "json", "xml", "html", "htm", "vcf"),
    "Book": ("epub", "mobi", "azw3"), "Archive": ("zip", "rar", "7z", "tar", "gz"), "App file": ("apk", "apks", "xapk"),
}
KIND = {ext: kind for kind, exts in TYPES.items() for ext in exts}
LARGE = 10 * 2 ** 20


def kind(item: Item) -> str:
    return KIND.get(extension(item.path), "Other")


def list_documents(phone: Phone, user: int = 0) -> list[Item]:
    """Newest first. Apps' private folders and hidden files are left alone."""
    root = f"/storage/emulated/{user}"
    names = " -o ".join(f"-iname '*.{e}'" for e in KIND)
    # Android's own file index is quicker, but was wrong about hundreds of files on a real phone.
    command = (f"find {root} \\( -path {root}/Android/data -o -path {root}/Android/obb -o -name '.?*' \\) -prune -o "
               f"-type f \\( {names} \\) -exec stat -c '%s|%Y|%n' {{}} + 2>/dev/null; echo END")
    for _ in range(2):  # Wi-Fi connections drop now and then
        r = phone.shell(command, 180)
        if r.output.rstrip().endswith("END"):
            break
    else:
        raise RuntimeError("The search was interrupted. Check the connection and click Rescan.")
    found = [Item(-n, False, m[3], int(m[1]), int(m[2]), mime=KIND[extension(m[3])])
             for n, m in enumerate(re.finditer(r"^(\d+)\|(\d+)\|(/.+)$", r.output, re.M), 1)]
    return sorted(found, key=lambda i: -i.taken)


def by_size(items: list[Item]) -> dict[int, list[Item]]:
    groups = defaultdict(list)
    for i in items:
        if i.size:
            groups[i.size].append(i)
    return groups


_COPY = re.compile(r"(?:[\s_\-]*(?:\(\d+\)|\[\d+\]|-\s?copy|\bcopy\b(?:\s?\d+)?|\bfinal\b|\b(?:v|ver|rev)[\s.]?\d+(?:\.\d+)*))+$", re.I)


def base_name(item: Item) -> str:
    """'Report (2).pdf', 'report_v3.pdf' and 'Report - Copy.pdf' all give 'report.pdf'."""
    stem = item.name[:-len(extension(item.path)) - 1].replace("_", " ")
    return f"{_COPY.sub('', stem).strip().lower() or stem.lower()}.{extension(item.path)}"


def versions(items: list[Item]) -> list[list[Item]]:
    """Files whose names say they are versions of one another, newest first."""
    groups = defaultdict(list)
    for i in items:
        groups[base_name(i)].append(i)
    out = [sorted(g, key=lambda i: -i.taken) for g in groups.values() if len(g) > 1]
    return sorted(out, key=lambda g: -sum(i.size for i in g[1:]))
