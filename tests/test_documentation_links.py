"""Catch broken local links and heading anchors in the maintained guides."""

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit


def _documents(root: Path) -> list[Path]:
    documents: list[Path] = []
    excluded = {".git", ".venv", "venv", "node_modules", "__pycache__"}
    for current, directories, filenames in os.walk(root):
        directories[:] = [directory for directory in directories if directory not in excluded]
        documents.extend(Path(current) / name for name in filenames if name.endswith(".md"))
    return sorted(documents)


def _without_code_blocks(content: str) -> str:
    return re.sub(r"(?ms)^\s*(`{3,}|~{3,}).*?^\s*\1\s*$", "", content)


def _anchors(content: str) -> set[str]:
    content = _without_code_blocks(content)
    anchors = set(re.findall(r"<[^>]+\b(?:id|name)=[\"\']([^\"\']+)[\"\']", content))
    counts: dict[str, int] = {}
    for heading in re.findall(r"(?m)^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", content):
        heading = re.sub(r"<[^>]*>", "", heading)
        heading = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", heading)
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        occurrence = counts.get(slug, 0)
        counts[slug] = occurrence + 1
        anchors.add(f"{slug}-{occurrence}" if occurrence else slug)
    return anchors


def test_documentation_local_links_exist() -> None:
    root = Path(__file__).parents[1]
    for document in _documents(root):
        content = _without_code_blocks(document.read_text(encoding="utf-8"))
        targets = re.findall(r"\]\(([^)]+)\)", content)
        targets += re.findall(r'<(?:img|a)\b[^>]*\b(?:src|href)="([^"]+)"', content)
        targets += re.findall(r"(?m)^ {0,3}\[[^]]+\]:\s*(\S+)", content)
        for target in targets:
            target = target.strip().strip("<>")
            parsed = urlsplit(target)
            if parsed.scheme or target.startswith("//"):
                continue
            path = unquote(parsed.path)
            linked = document.parent / path if path else document
            assert linked.exists(), f"{document.relative_to(root)}: {target}"
            if parsed.fragment and linked.suffix.lower() == ".md":
                assert unquote(parsed.fragment) in _anchors(linked.read_text(encoding="utf-8")), (
                    f"{document.relative_to(root)}: {target} (missing heading anchor)"
                )


def test_current_documentation_has_no_release_candidate_references() -> None:
    root = Path(__file__).parents[1]
    pattern = re.compile(
        r"\b(?:v)?\d+\.\d+\.\d+rc\d+\b|release candidate|physical-candidate-rc", re.I
    )
    for document in _documents(root):
        assert not pattern.search(document.read_text(encoding="utf-8")), document
