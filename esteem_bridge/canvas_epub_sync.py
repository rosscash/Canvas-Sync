#!/usr/bin/env python3
"""ESTEEM Bridge v2.9: Canvas exports -> linked Obsidian course knowledge graph + files.

Interactive Canvas browser UI only: no Canvas API calls, credential interception,
permission bypass, hidden endpoints, or remote data uploads. Browser automation is
optional and requires local permission to use student-facing controls.
Python 3.9+, plus Playwright for --setup/--sync. Other modes use stdlib only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
from html.parser import HTMLParser
import io
import json
import re
import shutil
import sys
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit, urljoin, quote

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "canvas_config.json"
CHAPTER_EXTENSIONS = (".xhtml", ".html", ".htm")
DROP_TAGS = {"script", "style", "svg", "nav"}


def safe_resource_url(raw: str, canvas_export_url: str = "") -> Optional[str]:
    """Preserve URLs actually present in ePub HTML; never guess a Canvas file ID.

    Accept HTTP(S) links, and known Canvas site-root-relative paths when the
    user's configured export page supplies the Canvas origin. EPUB-local paths
    are intentionally left unlinked; resolving them as Canvas file URLs could
    silently produce wrong links.
    """
    href = html.unescape(raw or "").strip()
    if not href or any(ord(c) < 32 for c in href):
        return None
    parsed = urlsplit(href)
    if parsed.scheme.lower() in {"https", "http"} and parsed.hostname:
        candidate = href
    elif href.startswith("//"):
        candidate = "https:" + href
    elif href.startswith("/") and re.match(r"^/(?:courses|files|users|groups)/", href, re.I):
        origin = urlsplit(canvas_export_url)
        if origin.scheme != "https" or not origin.hostname:
            return None
        candidate = urljoin(f"https://{origin.netloc}/", href.lstrip("/"))
    else:
        return None
    full = urlsplit(candidate)
    if full.scheme.lower() not in {"https", "http"} or not full.hostname or full.username or full.password:
        return None
    # Avoid embedding single-use SSO redirect URLs in permanent Obsidian notes.
    if full.hostname.lower().endswith("okta.com") or "samlrequest" in full.query.lower():
        return None
    # Encode spaces while keeping Canvas query parameters intact. Angle-bracket
    # Markdown destinations are used so parentheses in URLs remain clickable.
    return quote(candidate, safe=":/?#[]@!$&'()*+,;=%-._~")


def markdown_link(label: str, url: str) -> str:
    label = clean_text(label).replace("\n", " ")
    label = label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    return f"[{label}](<{url}>)"


class TextExtractor(HTMLParser):
    def __init__(self, preserve_links: bool = False, canvas_export_url: str = ""):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = []
        self.preserve_links = preserve_links
        self.canvas_export_url = canvas_export_url
        self.anchor_stack = []
    def handle_starttag(self, tag, attrs):
        if tag in DROP_TAGS: self.hidden.append(tag)
        if not self.hidden and tag in {"p", "h1", "h2", "h3", "h4", "li", "div", "br", "tr", "section"}:
            self.parts.append("\n")
        if tag == "a" and not self.hidden and self.preserve_links:
            href = dict(attrs).get("href", "")
            self.anchor_stack.append((len(self.parts), safe_resource_url(href, self.canvas_export_url)))
    def handle_endtag(self, tag):
        if tag == "a" and self.preserve_links and self.anchor_stack:
            start, url = self.anchor_stack.pop()
            label = clean_text("".join(self.parts[start:]))
            if url and label:
                self.parts[start:] = [markdown_link(label, url)]
        if self.hidden and self.hidden[-1] == tag: self.hidden.pop()
        if not self.hidden and tag in {"p", "h1", "h2", "h3", "li", "div", "section"}:
            self.parts.append("\n")
    def handle_data(self, data):
        if not self.hidden: self.parts.append(data)
    def text(self):
        return clean_text("".join(self.parts))


def clean_text(raw: str) -> str:
    raw = html.unescape(raw).replace("\xa0", " ")
    raw = re.sub(r"[ \t]+", " ", raw)
    raw = re.sub(r" *\n *", "\n", raw)
    raw = re.sub(r"\n{3,}", "\n\n", raw)
    return raw.strip()


def file_stem(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", value)
    value = re.sub(r"\s+", " ", value).strip(" .-")
    return value[:92].rstrip(" .-") or "Untitled"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_config() -> dict:
    if not CONFIG_FILE.exists():
        raise RuntimeError("Missing canvas_config.json. Copy canvas_config.example.json and edit it first.")
    config = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    if not config.get("vault_folder"):
        raise RuntimeError("Set vault_folder in canvas_config.json to your existing Obsidian vault path.")
    return config


def selected(course: str, config: dict) -> bool:
    choices = config.get("courses") or []
    if choices:
        return course in choices
    prefix = config.get("course_prefix", "")
    return bool(prefix and course.startswith(prefix))


def display_course_name(course: str) -> str:
    """Strip Canvas term/section IDs for human-readable Obsidian folders and reports.

    The complete course name is still used to locate Canvas rows and identify
    the course in stored state; only the display name is shortened.
    """
    return re.sub(r"^[A-Z]{2}\d{2}-[A-Z][A-Z0-9]*-\d+-\d+\s+", "", course, flags=re.I).strip() or course


def output_folder(config: dict) -> Path:
    # vault_folder can point at a dedicated course folder such as "02. ICL".
    # Do not create a second "ESTEEM" directory inside it.
    return Path(config["vault_folder"]).expanduser() / "Canvas"


def extract_epub(blob: bytes, preserve_links: bool = False, canvas_export_url: str = "") -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return named readable chapters and file hashes for non-chapter media."""
    chapters, media = {}, {}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for member in z.infolist():
            if member.is_dir(): continue
            # Ignore filenames that could escape a ZIP extraction: we never extract, but keep canonical names.
            name = member.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"): continue
            if member.file_size > 40_000_000: continue  # don't load enormous individual media blobs
            lower = name.lower()
            if lower.startswith("meta-inf/") or lower in {"mimetype"}: continue
            data = z.read(member)
            if lower.endswith(CHAPTER_EXTENSIONS):
                p = TextExtractor(preserve_links=preserve_links, canvas_export_url=canvas_export_url)
                p.feed(data.decode("utf-8", errors="replace"))
                text = p.text()
                # Navigation/index files tend to vary with packaging and aren't course material.
                base = name.rsplit("/", 1)[-1].lower()
                if base not in {"nav.xhtml", "toc.xhtml", "toc.html"} and text:
                    chapters[name] = text
            elif not lower.endswith((".opf", ".ncx", ".xml")):
                media[name] = sha(data)
    return chapters, media


def extract_zip_file_hashes(blob: bytes) -> Dict[str, str]:
    contents = {}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for member in z.infolist():
            if member.is_dir() or member.file_size > 100_000_000: continue
            name = member.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"): continue
            contents[name] = sha(z.read(member))
    return contents


COURSE_NOTE_LABELS = {
    "announcements": "Announcements",
    "assignments": "Assignments",
    "pages": "Course Pages",
    "quizzes": "Quizzes",
    "syllabus": "Syllabus",
    "topics": "Discussions",
    "discussions": "Discussions",
    "modules": "Modules",
    "files": "File Listings",
}

SAFE_ATTACHMENTS = {
    ".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls", ".xlsx", ".csv",
    ".txt", ".md", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
    ".epub", ".html", ".htm", ".rtf", ".odt", ".odp", ".ods", ".json",
}


def readable_note_names(chapters: Dict[str, str]) -> Dict[str, str]:
    """Keep a stable, descriptive filename per Canvas section across syncs."""
    names = {}
    used = set()
    for chapter in sorted(chapters):
        basename = chapter.replace("\\", "/").split("/")[-1]
        stem = re.sub(r"\.(xhtml|html|htm)$", "", basename, flags=re.I)
        label = COURSE_NOTE_LABELS.get(stem.lower()) or file_stem(stem.replace("_", " ").replace("-", " ")).title()
        filename = file_stem(label) + ".md"
        if filename.casefold() in used:
            filename = file_stem(label) + " - " + sha(chapter.encode())[:7] + ".md"
        names[chapter] = filename
        used.add(filename.casefold())
    return names


def cleanup_epub_text(text: str) -> str:
    """Strip repetitive ePub navigation lines; retain assignment and lecture text."""
    nav = re.compile(r"^(?:Back to (?:Table of contents|Announcements|Assignments|Pages|Quizzes|Topics|Syllabus|Discussions)|Return to Table of Contents)$", re.I)
    return clean_text("\n".join(line for line in text.splitlines() if not nav.match(line.strip())))


LINK_FORMAT_MARKER = "link_format: markdown-href-v1"
CANVAS_LINK_MAP = ROOT / "canvas_resource_links.json"
LINK_RX = re.compile(r"\[([^\]\n]+)\]\(<(https?://[^>\n]+)>\)")


def read_manual_links(course: str) -> Dict[str, str]:
    """Optional user-supplied explicit URLs for EPUBs with only plain filenames."""
    if not CANVAS_LINK_MAP.exists():
        return {}
    data = json.loads(CANVAS_LINK_MAP.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("canvas_resource_links.json must contain a JSON object")
    links = data.get(display_course_name(course), {})
    if not isinstance(links, dict):
        raise ValueError(f"The manual links for {display_course_name(course)} must be a JSON object")
    return {str(title).strip(): safe_resource_url(str(url))
            for title, url in links.items() if safe_resource_url(str(url))}


def enrich_manual_links(text: str, manual_links: Dict[str, str]) -> str:
    """Add a real link only when a complete standalone line matches a user map."""
    if not manual_links:
        return text
    output = []
    for line in text.splitlines():
        title = line.strip()
        # Do not replace hyperlinks already extracted from EPUB source HTML.
        if title in manual_links and not LINK_RX.search(line):
            indent = line[:len(line) - len(line.lstrip())]
            output.append(indent + markdown_link(title, manual_links[title]))
        else:
            output.append(line)
    return "\n".join(output)


def write_resource_links_report(course_dir: Path, linked_chapters: Dict[str, str],
                                plain_chapters: Dict[str, str], manual_links: Dict[str, str]):
    """Report links preserved and filenames that may still need manual URLs."""
    found = {}
    for chapter, body in linked_chapters.items():
        for label, url in LINK_RX.findall(body):
            if (label, url) not in found:
                found[(label, url)] = readable_note_names(linked_chapters).get(chapter, chapter)
    linked_titles = {re.sub(r"\\([\[\]])", r"\1", name).casefold()
                     for name, url in found}
    orphan = set()
    for body in plain_chapters.values():
        for line in body.splitlines():
            candidate = line.strip()
            if re.search(r"\.(?:pdf|docx?|pptx?|xlsx?)$", candidate, re.I) and len(candidate) < 220:
                if candidate.casefold() not in linked_titles:
                    orphan.add(candidate)
    report = ["# Canvas Resource Links", "",
              "These hyperlinks were present in the exported ePub or explicitly supplied in `canvas_resource_links.json`.",
              "A link is not proof that its destination is currently accessible.", "",
              f"**Clickable source links:** {len(found)}", ""]
    if found:
        report += ["## Clickable resources", ""]
        for (label, url), note in sorted(found.items(), key=lambda pair: pair[0][0].casefold())[:500]:
            report.append(f"- {markdown_link(label, url)} — `{note}`")
        if len(found)>500:
            report.append(f"- And {len(found)-500} more links in the source notes")
    else:
        report += ["No usable HTTP(S) links were present in the imported text.", ""]
    if orphan:
        report += ["", "## Filenames with no matching extracted hyperlink", "",
                   "These references may be plain text in the ePub. To link them, copy the real URL from Canvas",
                   "and add the exact displayed filename under this course in `canvas_resource_links.json`.", ""]
        report.extend(f"- {name}" for name in sorted(orphan)[:200])
    (course_dir / "Canvas Resource Links.md").write_text("\n".join(report).rstrip() + "\n", encoding="utf-8")


def is_importer_owned(path: Path) -> bool:
    try:
        return "type: canvas-epub-generated" in path.read_text(encoding="utf-8")[:400]
    except (UnicodeError, OSError):
        return False


def archive_owned_note(note: Path, course_dir: Path):
    if not is_importer_owned(note):
        return False
    archive = course_dir / "Archived Notes" / "Legacy Generated Notes"
    archive.mkdir(parents=True, exist_ok=True)
    destination = archive / note.name
    if destination.exists():
        destination = archive / f"{note.stem}-{sha(note.read_bytes())[:8]}.md"
    shutil.move(str(note), str(destination))
    return True


def needs_note_cleanup(course_dir: Path, chapters: Dict[str, str]) -> bool:
    folder = course_dir / "Generated Notes"
    if not folder.exists():
        return True
    desired = set(readable_note_names(chapters).values())
    current = {p.name for p in folder.glob("*.md") if is_importer_owned(p)}
    if current != desired:
        return True
    # Refresh v2.6 notes once so previously discarded HTML hyperlinks reappear.
    return any(LINK_FORMAT_MARKER not in p.read_text(encoding="utf-8")[:600]
               for p in folder.glob("*.md") if is_importer_owned(p))


def render_notes(course_dir: Path, course: str, chapters: Dict[str, str], now: dt.datetime,
                 manual_links: Optional[Dict[str, str]] = None) -> dict:
    """Migrate the old hashed filenames safely, and write human-readable Canvas notes."""
    folder = course_dir / "Generated Notes"
    folder.mkdir(parents=True, exist_ok=True)
    filenames = readable_note_names(chapters)
    expected = set(filenames.values())
    archived = 0
    for old in sorted(folder.glob("*.md")):
        if old.name not in expected and archive_owned_note(old, course_dir):
            archived += 1
    written = 0
    protected = []
    for source_chapter, filename in filenames.items():
        note = folder / filename
        if note.exists() and not is_importer_owned(note):
            protected.append(filename)
            continue  # Never overwrite user-created notes, even if names collide.
        contents = cleanup_epub_text(enrich_manual_links(chapters[source_chapter], manual_links or {}))
        label = note.stem
        rendered = (
            f"---\ntype: canvas-epub-generated\n{LINK_FORMAT_MARKER}\ncourse: {yaml_safe(course)}\n"
            f"source_chapter: {yaml_safe(source_chapter)}\n"
            f"last_synced: {yaml_safe(now.isoformat(timespec='seconds'))}\n---\n\n"
            f"# {label}\n\n{contents}\n\n"
            "> Automatically generated from a Canvas ePub export. Check Canvas for authoritative current requirements.\n"
        )
        if not note.exists() or note.read_text(encoding="utf-8") != rendered:
            note.write_text(rendered, encoding="utf-8")
            written += 1
    return {"notes": len(filenames), "archived_old_names": archived, "written": written, "protected": protected}


# --- Automatic Obsidian course linking (v2.8) ---------------------------------
# These are ordinary relative Markdown links; Obsidian recognises them as
# internal-note connections in its graph view. No online AI or Canvas API is used.
COURSE_HUB_MARKER = 'type: canvas-course-home'
CANVAS_INDEX_MARKER = 'type: canvas-master-index'
FILE_INDEX_MARKER = 'type: canvas-files-index'
LINK_BLOCK_START = '<!-- ESTEEM-BRIDGE-COURSE-LINK-START -->'
LINK_BLOCK_END = '<!-- ESTEEM-BRIDGE-COURSE-LINK-END -->'


def local_note_link(label: str, relative_path: Path) -> str:
    """Obsidian-compatible relative Markdown link; always target a real local file."""
    from urllib.parse import quote
    href = quote(relative_path.as_posix(), safe='/-._~')
    return markdown_link(label, href)


def generated_file(path: Path, marker: str) -> bool:
    try:
        return path.is_file() and marker in path.read_text(encoding='utf-8')[:700]
    except (OSError, UnicodeError):
        return False


def choose_generated_file(folder: Path, preferred: str, fallback: str, marker: str) -> Optional[Path]:
    """Avoid overwriting personal files sharing names with our generated hub."""
    for name in (preferred, fallback):
        candidate = folder / name
        if not candidate.exists() or generated_file(candidate, marker):
            return candidate
    print(f'WARNING: Both generated-note names are occupied by personal files in {folder}; skipping.', flush=True)
    return None


def write_generated_file(path: Optional[Path], marker: str, content: str) -> bool:
    if path is None:
        return False
    if path.exists() and not generated_file(path, marker):
        print(f'WARNING: Won\'t overwrite user-created file: {path}', flush=True)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding='utf-8') == content:
        return False
    path.write_text(content, encoding='utf-8')
    return True


def set_course_backlink(note: Path, course_hub: Path) -> bool:
    """Insert/refresh one marked backlink in importer-owned notes; preserve all else."""
    if not is_importer_owned(note):
        return False
    original = note.read_text(encoding='utf-8')
    base = re.sub(
        re.escape(LINK_BLOCK_START) + r'.*?' + re.escape(LINK_BLOCK_END) + r'\n?',
        '', original, flags=re.S
    ).rstrip()
    # Generated Notes is exactly one directory below the course directory.
    destination = Path('..') / course_hub.name
    block = (f'{LINK_BLOCK_START}\n'
             f'**Course:** {local_note_link(course_hub.stem, destination)}\n'
             f'{LINK_BLOCK_END}')
    desired = base + '\n\n' + block + '\n'
    if original != desired:
        note.write_text(desired, encoding='utf-8')
        return True
    return False


def build_course_file_index(course_dir: Path, course_title: str) -> Optional[Path]:
    source_folder = course_dir / 'Course Files'
    if not source_folder.is_dir():
        return None
    files = sorted((p for p in source_folder.rglob('*') if p.is_file() and not p.is_symlink()),
                   key=lambda p: str(p).casefold())
    if not files:
        return None
    target = choose_generated_file(course_dir, 'Course Files Index.md',
                                   'Course Files Index (Bridge).md', FILE_INDEX_MARKER)
    if target is None:
        return None
    lines = ['---', FILE_INDEX_MARKER, f'course: {yaml_safe(course_title)}', '---', '',
             f'# {course_title} — Course Files', '',
             'These links point to files already downloaded into this Obsidian vault.',
             'Not every file mentioned in Canvas necessarily appears here.', '']
    for f in files[:500]:
        path = f.relative_to(course_dir)
        lines.append(f'- {local_note_link(path.name, path)}')
    if len(files) > 500:
        lines += ['', f'{len(files) - 500} additional files omitted from this index.']
    write_generated_file(target, FILE_INDEX_MARKER, '\n'.join(lines).rstrip() + '\n')
    return target


def build_all_course_links(config: dict) -> dict:
    """Link only existing imported material; never download or alter user-owned notes.

    Called during live sync, offline reorganisation and --link-existing, so daily
    sync stays automatic while historical exports can be linked without SSO.
    """
    home = output_folder(config)
    home.mkdir(parents=True, exist_ok=True)
    master = choose_generated_file(home, 'ESTEEM Canvas Index.md',
                                   'ESTEEM Canvas Index (Bridge).md', CANVAS_INDEX_MARKER)
    entries = []
    counts = {'courses': 0, 'notes_linked': 0, 'course_homes_written': 0,
              'indexes_written': 0, 'skipped_user_notes': 0}
    for course in config.get('courses') or []:
        title = display_course_name(course)
        course_dir = home / file_stem(title)
        notes_dir = course_dir / 'Generated Notes'
        if not notes_dir.is_dir():
            continue
        source_notes = sorted((p for p in notes_dir.glob('*.md') if is_importer_owned(p)),
                              key=lambda p: p.name.casefold())
        counts['skipped_user_notes'] += sum(1 for p in notes_dir.glob('*.md')
                                            if not is_importer_owned(p))
        if not source_notes:
            continue
        hub = choose_generated_file(course_dir, f'{file_stem(title)}.md',
                                    f'{file_stem(title)} (Canvas Hub).md', COURSE_HUB_MARKER)
        if hub is None:
            continue
        file_index = build_course_file_index(course_dir, title)
        lines = ['---', COURSE_HUB_MARKER, f'course: {yaml_safe(course)}', '---', '',
                 f'# {title}', '',
                 'Automatically linked Canvas course materials. The live Canvas course remains authoritative.', '']
        if master is not None:
            lines.append(f'{local_note_link("← All ESTEEM courses", Path("..") / master.name)}')
            lines.append('')
        lines += ['## Imported course notes', '']
        for note in source_notes:
            lines.append(f'- {local_note_link(note.stem, Path("Generated Notes") / note.name)}')
        supporting = []
        for name in ('Canvas Resource Links.md', 'Imported Course Files.md'):
            if (course_dir / name).is_file():
                supporting.append(course_dir / name)
        if file_index is not None:
            supporting.append(file_index)
        if supporting:
            lines += ['', '## Resources', '']
            for doc in supporting:
                lines.append(f'- {local_note_link(doc.stem, Path(doc.name))}')
        updates = course_dir / 'Updates'
        if updates.is_dir():
            items = sorted(updates.glob('*.md'), reverse=True)[:5]
            if items:
                lines += ['', '## Recent detected updates', '']
                for update in items:
                    lines.append(f'- {local_note_link(update.stem, Path("Updates") / update.name)}')
        if write_generated_file(hub, COURSE_HUB_MARKER, '\n'.join(lines).rstrip() + '\n'):
            counts['course_homes_written'] += 1
        for note in source_notes:
            if set_course_backlink(note, hub):
                counts['notes_linked'] += 1
        entries.append((title, hub.relative_to(home)))
        counts['courses'] += 1
    if master is not None and entries:
        index_lines = ['---', CANVAS_INDEX_MARKER, '---', '', '# ESTEEM — Canvas Courses', '',
                       'Automatically linked from your existing Canvas ePub imports.',
                       'The Canvas website remains authoritative for deadlines and course requirements.', '',
                       '## Courses', '']
        for title, relative in entries:
            index_lines.append(f'- {local_note_link(title, relative)}')
        report = home / 'Latest Canvas Sync.md'
        if report.exists():
            index_lines += ['', '## Sync status', '',
                            local_note_link('Latest Canvas Sync', Path(report.name))]
        if write_generated_file(master, CANVAS_INDEX_MARKER, '\n'.join(index_lines).rstrip() + '\n'):
            counts['indexes_written'] += 1
    return counts


def unpack_course_files(course_dir: Path, archive_path: Optional[Path]) -> dict:
    """Extract only document/media formats from the student-facing associated ZIP.

    Preserves paths below 'Course Files'; rejects traversal, symlinks, oversized
    entries, high compression ratios, and executable/unknown file types.
    """
    result = {"extracted": 0, "skipped": 0, "available": False, "names": []}
    if archive_path is None or not archive_path.exists():
        return result
    output = course_dir / "Course Files"
    extracted_total = 0
    with zipfile.ZipFile(archive_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            # ZIP external attributes can encode symbolic links.
            import stat
            if stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK:
                result["skipped"] += 1; continue
            path = info.filename.replace("\\", "/")
            parts = path.split("/")
            if (path.startswith("/") or not parts or any(x in ("", ".", "..") for x in parts)
                    or re.match(r"^[A-Za-z]:", path)):
                result["skipped"] += 1; continue
            extension = Path(parts[-1]).suffix.lower()
            if extension not in SAFE_ATTACHMENTS:
                result["skipped"] += 1; continue
            if (info.file_size > 100_000_000
                    or extracted_total + info.file_size > 750_000_000
                    or (info.file_size > 1_000_000 and info.file_size > 250 * max(info.compress_size, 1))):
                result["skipped"] += 1; continue
            cleaned = [file_stem(part) for part in parts]
            target = output.joinpath(*cleaned)
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.resolve().is_relative_to(output.resolve()):
                result["skipped"] += 1; continue
            # Avoid writes when unchanged (stable Obsidian file timestamps).
            data = z.read(info)
            if not target.exists() or sha(target.read_bytes()) != sha(data):
                target.write_bytes(data)
                result["extracted"] += 1
            result["names"].append(parts[-1])
            extracted_total += len(data)
    result["available"] = True
    return result


def latest_snapshot_exports(course_dir: Path) -> Tuple[Optional[Path], Optional[Path]]:
    snapshots = course_dir / "Snapshots"
    epubs = sorted(snapshots.glob("*.epub")) if snapshots.exists() else []
    if not epubs:
        return None, None
    newest = epubs[-1]
    associated = snapshots / f"{newest.stem}_associated.zip"
    if not associated.exists():
        zips = sorted(snapshots.glob("*_associated.zip"))
        associated = zips[-1] if zips else None
    return newest, associated


def write_file_status(course_dir: Path, chapters: Dict[str, str], extraction: dict):
    """Distinguish an EPUB filename reference from an actual imported document."""
    available_names = set(name.casefold() for name in extraction["names"])
    referenced = set()
    for body in chapters.values():
        for line in body.splitlines():
            line = line.strip().lstrip("-• ")
            if re.search(r"\.(?:pdf|docx?|pptx?|xlsx?)\s*$", line, flags=re.I):
                if len(line) < 210:
                    referenced.add(line)
    missing = [name for name in sorted(referenced) if name.casefold() not in available_names]
    lines = ["# Imported Course Files", "",
             f"Associated-file archive available: **{'yes' if extraction['available'] else 'no'}**", "",
             f"Recognised documents in associated export: **{len(extraction['names'])}**", "",
             f"New or changed local files written during this run: **{extraction['extracted']}**", "",
             f"Files skipped (unsupported type or safety limit): **{extraction['skipped']}**", "",
             "Files successfully unpacked appear in `Course Files/`.", "",
             "A document name shown in an ePub is only a reference; it is not proof that the document was downloaded.", ""]
    if missing:
        lines += ["## Named in the ePub but not matched in the associated export", "",
                  "Check Canvas manually for these. Some names may differ slightly between the ePub and ZIP.", ""]
        lines += [f"- {name}" for name in missing[:150]]
    (course_dir / "Imported Course Files.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def organize_existing(config: dict) -> dict:
    """Offline migration of already-downloaded ePub snapshots, no Canvas login."""
    home = output_folder(config)
    courses = config.get("courses") or []
    if not courses:
        raise RuntimeError("Set the courses list in canvas_config.json before organizing existing snapshots")
    print("Organizing previously imported Canvas material (offline; no login required)...", flush=True)
    total = {"courses": 0, "notes": 0, "archived_old_names": 0, "files": 0}
    now = dt.datetime.now().astimezone()
    for course in courses:
        name = display_course_name(course)
        folder = home / file_stem(name)
        epub, associated = latest_snapshot_exports(folder)
        if not epub:
            print(f"  SKIP {name}: no stored ePub snapshot")
            continue
        epub_blob = epub.read_bytes()
        chapters, _ = extract_epub(epub_blob)
        linked_chapters, _ = extract_epub(epub_blob, preserve_links=True,
                                           canvas_export_url=config.get("export_page_url", ""))
        manual_links = read_manual_links(course)
        linked_chapters = {name: enrich_manual_links(body, manual_links) for name, body in linked_chapters.items()}
        if not chapters:
            print(f"  SKIP {name}: no readable chapters")
            continue
        rendered = render_notes(folder, course, linked_chapters, now)
        unpacked = unpack_course_files(folder, associated)
        write_file_status(folder, chapters, unpacked)
        write_resource_links_report(folder, linked_chapters, chapters, manual_links)
        total["courses"] += 1
        total["notes"] += rendered["notes"]
        total["archived_old_names"] += rendered["archived_old_names"]
        total["files"] += len(unpacked["names"])
        print(f"  {name}: {rendered['notes']} readable notes, {len(unpacked['names'])} associated files")
    total['linking'] = build_all_course_links(config)
    print("Completed:", json.dumps(total, ensure_ascii=False))
    return total


def compare(old: dict, new: dict) -> List[Tuple[str, str]]:
    changes = []
    for k in sorted(new.keys() - old.keys()): changes.append(("added", k))
    for k in sorted(old.keys() - new.keys()): changes.append(("removed", k))
    for k in sorted(old.keys() & new.keys()):
        if old[k] != new[k]: changes.append(("changed", k))
    return changes


def yaml_safe(raw: str) -> str:
    return json.dumps(raw, ensure_ascii=False)


def process_files(course: str, epub: Path, attachments: Optional[Path], config: dict) -> dict:
    """Process one course's downloaded exports, preserve hashes and originals."""
    dest = output_folder(config)
    course_dir = dest / file_stem(display_course_name(course))
    statefile = course_dir / "state.json"
    course_dir.mkdir(parents=True, exist_ok=True)
    state = json.loads(statefile.read_text(encoding="utf-8")) if statefile.exists() else {}
    if state and state.get("course") and state["course"] != course:
        raise RuntimeError(
            f"Course folder name collision: '{display_course_name(course)}' already contains "
            f"'{state['course']}'. Choose separate term folders before syncing both courses."
        )
    old_chapters = state.get("chapters", {})
    old_media = state.get("media", {})
    old_attachments = state.get("attachments", {})

    epub_blob = epub.read_bytes()
    chapters, media = extract_epub(epub_blob)
    linked_chapters, _ = extract_epub(epub_blob, preserve_links=True,
                                       canvas_export_url=config.get("export_page_url", ""))
    manual_links = read_manual_links(course)
    linked_chapters = {name: enrich_manual_links(body, manual_links) for name, body in linked_chapters.items()}
    new_chapters = {p: sha(body.encode("utf-8")) for p, body in chapters.items()}
    if not chapters:
        raise RuntimeError("This ePub has no readable HTML chapters. Check that the download is complete.")
    archive_hash = sha(epub_blob)
    attachment_hashes = dict(old_attachments)
    if attachments is not None:
        attachment_hashes = extract_zip_file_hashes(attachments.read_bytes())

    is_first = not statefile.exists()
    chap_changes = compare(old_chapters, new_chapters)
    med_changes = compare(old_media, media)
    att_changes = compare(old_attachments, attachment_hashes) if attachments else []
    material_changes = bool(chap_changes or med_changes or att_changes)

    now = dt.datetime.now().astimezone()
    stamp = now.strftime("%Y%m%d_%H%M%S")
    if material_changes:
        originals = course_dir / "Snapshots"
        originals.mkdir(exist_ok=True)
        snap = originals / f"{stamp}.epub"
        if snap.exists(): snap = originals / f"{stamp}_{archive_hash[:8]}.epub"
        shutil.copyfile(epub, snap)
        if attachments is not None:
            shutil.copyfile(attachments, originals / f"{snap.stem}_associated.zip")
        if not is_first:
            lines = [f"# Canvas updates: {display_course_name(course)}", "", f"Checked: {now.isoformat(timespec='minutes')}", ""]
            for label, changes in (("Course pages / chapters", chap_changes), ("Embedded media", med_changes), ("Associated files", att_changes)):
                if changes:
                    lines.append(f"## {label}")
                    lines.extend(f"- **{what}**: `{name}`" for what, name in changes)
                    lines.append("")
            lines.append("This report compares exported files; some Canvas information may not be included in an ePub.")
            reportfile = course_dir / "Updates" / f"{stamp}.md"
            reportfile.parent.mkdir(exist_ok=True)
            reportfile.write_text("\n".join(lines) + "\n", encoding="utf-8")

    tidy = material_changes or needs_note_cleanup(course_dir, chapters)
    if tidy:
        render_notes(course_dir, course, linked_chapters, now)
    write_resource_links_report(course_dir, linked_chapters, chapters, manual_links)
    # Attachments were previously only archived as ZIPs. Unpack even when
    # chapter hashes haven't changed, and recover older saved associated ZIPs.
    _, associated_snapshot = latest_snapshot_exports(course_dir)
    extraction = unpack_course_files(course_dir, attachments if attachments else associated_snapshot)
    write_file_status(course_dir, chapters, extraction)
    # Rebuild the course graph even on 'no changes': a newly installed bridge
    # should connect old notes without requiring a changed Canvas export.
    build_all_course_links(config)

    if material_changes or is_first:
        state = {
            "course": course, "chapters": new_chapters, "media": media,
            "attachments": attachment_hashes, "last_checked": now.isoformat(timespec="seconds"),
            "last_epub_sha256": archive_hash,
            "last_material_change": now.isoformat(timespec="seconds"),
        }
    else:
        state["last_checked"] = now.isoformat(timespec="seconds")
    statefile.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"course": course, "baseline": is_first, "changed": material_changes,
            "chapters": chap_changes, "media": med_changes, "attachments": att_changes,
            "associated_files": len(extraction["names"]),
            "checked": now.isoformat(timespec="minutes")}


def write_report(results: List[dict], config: dict) -> Path:
    home = output_folder(config)
    home.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now().astimezone()
    report = home / "Latest Canvas Sync.md"
    lines = ["# Latest Canvas Sync", "", f"Checked: {now.isoformat(timespec='minutes')}", "",]
    for r in results:
        course = display_course_name(r["course"])
        if "error" in r:
            lines.append(f"- **{course}** — ERROR: {r['error']}")
        elif r["baseline"]:
            lines.append(f"- **{course}** — baseline stored (future exports will be compared)")
        elif r["changed"]:
            lines.append(f"- **{course}** — {sum(len(r[k]) for k in ('chapters','media','attachments'))} detected changes")
        else:
            lines.append(f"- **{course}** — no material changes detected")
    lines += ["", "This is a comparison of accessible downloaded exports, not a guarantee that all Canvas updates were captured."]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def parse_import_spec(spec: str) -> Tuple[str, Path, Optional[Path]]:
    # COURSE::PATH.epub::PATH.zip (zip optional); avoid colons as delimiters due to Windows drive syntax.
    bits = spec.split("::")
    if len(bits) not in (2, 3): raise ValueError("Use --import 'COURSE::C:\\path\\file.epub[::C:\\path\\files.zip]'")
    return bits[0], Path(bits[1]), Path(bits[2]) if len(bits) == 3 else None


def locate_course_row(page, course: str):
    """Find a course's controls in the live Canvas export list.

    Canvas may put the name and controls in different table cells. Prefer the
    exact visible course label, then fall back to a table/list row containing
    its complete unique course code. Never search the whole document for a
    generic 'Generate ePub' control, which could click the wrong course.
    """
    exact = page.get_by_text(course, exact=True).first
    if exact.count():
        candidate = exact
        for _ in range(7):
            candidate = candidate.locator("xpath=..")
            if candidate.get_by_text(re.compile(r"(?:Generate|Regenerate|Download) ePub", re.I)).count():
                return candidate

    for tag in ("tr", "li"):
        rows = page.locator(tag).filter(has_text=course)
        for i in range(min(rows.count(), 15)):
            row = rows.nth(i)
            if row.get_by_text(re.compile(r"(?:Generate|Regenerate|Download) ePub", re.I)).count():
                return row
    raise RuntimeError("Course not found with usable export controls on the current page")


def action(row, label: str):
    """Locate Canvas's clickable link case-insensitively.

    Notre Dame's export UI labels the attachment control 'Download associated files'
    (lowercase), unlike the title-cased official documentation. Playwright's
    exact=True string match is case-sensitive, so prefer an accessible-name regex.
    """
    pattern = re.compile(r"^\s*" + r"\s+".join(map(re.escape, label.split())) + r"\s*$", re.I)
    link = row.get_by_role("link", name=pattern).first
    if link.count():
        return link
    button = row.get_by_role("button", name=pattern).first
    if button.count():
        return button
    return row.get_by_text(pattern).first


def generation_stamp(row_text: str) -> str:
    """Read Canvas's visible 'Generated:' indicator where available.

    Text is intentionally treated as visible UI, never a hidden API or cookie.
    """
    # Match only the time; some Canvas layouts place download links on the
    # same text line as the generated timestamp.
    match = re.search(r"Generated\s*:\s*(\d{1,2}:\d{2}(?:\s*[AP]M)?)\b", row_text, flags=re.I)
    if not match: return ""
    return match.group(1).strip()


def wait_export_ready(page, course: str, started_at: float, regenerated: bool, timeout_s: int,
                      before_stamp: str = ""):
    # Canvas may refresh row content asynchronously or on reload; never use direct/internal APIs.
    last_reload = time.monotonic()
    saw_working = False
    while time.monotonic() - started_at < timeout_s:
        try:
            row = locate_course_row(page, course)
            t = row.inner_text(timeout=10000)
            low = t.lower()
            if "generating" in low or "exporting" in low or "processing" in low:
                saw_working = True
            ready = ("download epub" in low and "regenerate epub" in low
                     and not any(s in low for s in ("generating", "exporting", "processing")))
            # For regeneration, visible pre-existing download links might still point to the
            # old export. Require the generation label to change, or an observed processing
            # transition; otherwise fail safely instead of presenting stale output as current.
            if ready:
                if not regenerated: return row
                current_stamp = generation_stamp(t)
                if before_stamp and current_stamp and current_stamp != before_stamp:
                    return row
                if saw_working: return row
        except Exception:
            pass
        page.wait_for_timeout(3000)
        if time.monotonic() - last_reload > 30:
            page.reload(wait_until="domcontentloaded", timeout=45000)
            last_reload = time.monotonic()
    raise RuntimeError("Canvas export did not visibly finish or update. Avoiding a potentially stale download; try manual Regenerate ePub.")


def download_link(page, row, label: str, destination: Path) -> Optional[Path]:
    locator = action(row, label)
    if not locator.count(): return None
    with page.expect_download(timeout=60000) as req:
        locator.click(timeout=30000)
    item = req.value
    destination.parent.mkdir(parents=True, exist_ok=True)
    item.save_as(str(destination))
    return destination


def page_host(page) -> str:
    """Use only the browser's hostname for diagnostics, never SSO query strings."""
    from urllib.parse import urlsplit
    return (urlsplit(page.url).hostname or "unknown").lower()


def matches_export_screen(page, expected_host: str) -> bool:
    """Verify hostname AND actual course export controls before trusting the page.

    A heading alone is not proof: a delayed SSO redirect or a stale rendering can
    show it transiently, causing a misleading 'course not found' failure.
    """
    if page_host(page) != expected_host:
        return False
    try:
        body = page.locator("body").inner_text(timeout=2000)
    except Exception:
        return False
    # Require a course list and ePub controls on the expected Canvas host.
    return (
        "download course content" in body.casefold()
        and "current courses" in body.casefold()
        and re.search(r"\b(?:Generate|Regenerate|Download) ePub\b", body, re.I) is not None
    )


def wait_for_canvas_export_page(page, expected_host: str, timeout_ms: int = 30000) -> bool:
    """Wait for a stable, verified Canvas export page, not an interim SSO state."""
    deadline = time.monotonic() + timeout_ms / 1000
    stable_since = None
    while time.monotonic() < deadline:
        if matches_export_screen(page, expected_host):
            if stable_since is None:
                stable_since = time.monotonic()
            # Confirm the same page twice, after redirects have time to settle.
            if time.monotonic() - stable_since >= 1.5:
                return True
        else:
            stable_since = None
        try:
            page.wait_for_timeout(500)
        except Exception:
            return False
    return False


def establish_canvas_page(page, *, setup: bool, interactive: bool,
                          expected_host: str) -> None:
    """Permit ordinary manual SSO sign-in, never bypass authentication."""
    if setup:
        print("Complete Imperial sign-in/MFA manually in the opened browser.")
        print("Open Canvas > Account > Settings > Download Course Content.")
        input("Once the course export list is visible, return here and press ENTER... ")
        if not wait_for_canvas_export_page(page, expected_host, timeout_ms=10000):
            raise RuntimeError(
                "Canvas course export list was not confirmed. "
                f"Browser host: {page_host(page)} (expected: {expected_host}). "
                "Open the export page in the Chromium tab and retry setup."
            )
        print("Canvas export page confirmed. Browser profile saved locally.")
        return

    print("Checking Canvas host AND course export list (SSO redirects may take time)...", flush=True)
    if wait_for_canvas_export_page(page, expected_host, timeout_ms=12000):
        print("Canvas export list verified on the correct site.", flush=True)
        return
    # Some SSO redirects complete after the initial page appears.
    if wait_for_canvas_export_page(page, expected_host, timeout_ms=20000):
        print("Canvas export list verified on the correct site.", flush=True)
        return

    print(f"Canvas export list not verified (current browser host: {page_host(page)}).", flush=True)
    if not interactive:
        raise RuntimeError(
            "The browser is not on a verified Canvas export page and interactive "
            "sign-in is disabled. Run with headless=false and sign in manually."
        )
    print("In the Chromium window, complete Imperial sign-in if prompted.")
    print("Then open Canvas > Account > Settings > Download Course Content.")
    input("When the full course list is visible, press ENTER here to continue... ")
    if not wait_for_canvas_export_page(page, expected_host, timeout_ms=10000):
        raise RuntimeError(
            "The browser still does not show the verified Canvas course list "
            f"(current host: {page_host(page)}; expected: {expected_host}). "
            "No course actions were attempted."
        )
    print("Canvas course list verified; continuing in the same browser.", flush=True)


def open_fresh_course_list(page, export_url: str, course: str, expected_host: str,
                           interactive: bool):
    """Reopen the original Canvas export listing before *every* course.

    A download, regeneration or a plain reload can leave Canvas on a partial
    or different DOM state. Do not assume the list remains usable after the
    previous course. This routine uses only the public, student-facing page.
    """
    last_reason = "unknown"
    for attempt in range(1, 4):
        if attempt > 1:
            print(f"  Reopening export list (attempt {attempt}/3)...", flush=True)
        try:
            page.goto(export_url, wait_until="domcontentloaded", timeout=60000)
            establish_canvas_page(page, setup=False, interactive=interactive,
                                  expected_host=expected_host)
            # The heading may render before the course rows. Allow up to 20 s
            # for the intended entry to appear after a fresh navigation.
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    if matches_export_screen(page, expected_host):
                        return locate_course_row(page, course)
                    last_reason = "course-list view changed or redirected"
                except Exception as exc:
                    last_reason = str(exc)
                page.wait_for_timeout(800)
        except Exception as exc:
            last_reason = f"{type(exc).__name__}: {exc}"
        # Do not print URLs; SSO URLs can contain sensitive request parameters.
        print(f"  NOTE: target course not available yet; browser host={page_host(page)}.", flush=True)
    raise RuntimeError(
        f"Course unavailable after three fresh visits to the export list "
        f"(browser host={page_host(page)}). "
        f"Last diagnostic: {last_reason}. "
        "Confirm this course is listed in Canvas; otherwise send only the terminal diagnostics."
    )


def browser_sync(config: dict, setup: bool, only_course: Optional[str] = None) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is not installed. Run: python -m pip install -r requirements_canvas.txt") from exc
    url = config.get("export_page_url", "").strip()
    export_page = urlsplit(url)
    expected_host = export_page.hostname
    if (export_page.scheme != "https" or not expected_host
            or export_page.username is not None or export_page.password is not None
            or export_page.path.rstrip("/") != "/epub_exports"):
        raise RuntimeError("Set export_page_url to the HTTPS /epub_exports page copied after signing in to Imperial Canvas.")
    profile = ROOT / "private_canvas_browser_profile"
    profile.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        # Dedicated profile; avoids attempting to control Chrome's normal personal profile.
        headless = bool(config.get("headless", False)) and not setup
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile), headless=headless, accept_downloads=True,
            viewport={"width": 1500, "height": 930},
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        establish_canvas_page(page, setup=setup, interactive=not headless, expected_host=expected_host)
        if setup:
            context.close()
            return
        # Only courses explicitly selected by course_prefix or a list in config.
        chosen = [only_course] if only_course else (config.get("courses") or [])
        if not chosen:
            # See all matching course titles available in the page's rows (robust to Canvas surrounding text).
            prefix = config.get("course_prefix", "")
            chosen = []
            visible_lines = page.locator("body").inner_text().splitlines() if prefix else []
            for line in visible_lines:
                line = line.strip()
                if line.startswith(prefix):
                    course = re.split(r"\s+(?:Generate|Regenerate|Download) ePub", line, 1)[0].strip()
                    if course and course not in chosen: chosen.append(course)
        if not chosen:
            context.close()
            raise RuntimeError("No selected courses found. Set the exact course names in canvas_config.json.")
        timeout = max(60, int(config.get("export_timeout_seconds", 360)))
        for course in chosen:
            print("Course:", course, flush=True)
            try:
                # A previous course's Generate/Download action can alter the
                # displayed page. Navigate to the real export URL, not reload.
                # Resolve the *target* row after every fresh visit.
                row = open_fresh_course_list(page, url, course,
                                             expected_host, interactive=not headless)
                initial = bool(action(row, "Generate ePub").count())
                trigger = "Generate ePub" if initial else "Regenerate ePub"
                if not action(row, trigger).count():
                    raise RuntimeError(f"No '{trigger}' link found")
                previous_stamp = generation_stamp(row.inner_text())
                action(row, trigger).click(timeout=30000)
                started = time.monotonic()
                row = wait_export_ready(page, course, started, not initial, timeout, previous_stamp)
                tempdir = ROOT / "private_downloads"
                tempdir.mkdir(exist_ok=True)
                coursekey = file_stem(course)
                epub = download_link(page, row, "Download ePub", tempdir / f"{coursekey}.epub")
                if epub is None: raise RuntimeError("Download ePub link did not appear")
                # Canvas may not provide an associated files link if there are no attachments.
                associated = download_link(page, row, "Download Associated Files", tempdir / f"{coursekey}-associated.zip")
                result = process_files(course, epub, associated, config)
                results.append(result)
                print("  ", "baseline" if result["baseline"] else "changes detected" if result["changed"] else "no changes", flush=True)
            except Exception as exc:
                results.append({"course": course, "error": str(exc)})
                print("  FAILED:", exc, file=sys.stderr, flush=True)
        context.close()
    report = write_report(results, config)
    print("Report:", report)
    if any("error" in r for r in results):
        raise RuntimeError("One or more courses did not sync; inspect the report")


def self_test() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        config = {"vault_folder": directory}
        def mkepub(s):
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w") as z:
                z.writestr("OEBPS/page1.xhtml", f"<html><body><h1>Lesson One</h1><p>{s}</p></body></html>")
                z.writestr("OEBPS/nav.xhtml", "<html>Index</html>")
            return b.getvalue()
        epub = Path(directory) / "test.epub"
        epub.write_bytes(mkepub("Read chapter 3."))
        a = process_files("FA26-ESTM-TEST", epub, None, config)
        assert a["baseline"] and a["changed"]
        b = process_files("FA26-ESTM-TEST", epub, None, config)
        assert not b["changed"]
        epub.write_bytes(mkepub("Read chapter 4."))
        c = process_files("FA26-ESTM-TEST", epub, None, config)
        assert c["changed"] and ("changed", "OEBPS/page1.xhtml") in c["chapters"]
        d = write_report([c], config)
        assert d.exists()
        zipp = Path(directory) / "files.zip"
        with zipfile.ZipFile(zipp, "w") as z: z.writestr("Week1/slides.pdf", b"fake-pdf-content")
        e = process_files("FA26-ESTM-TEST", epub, zipp, config)
        assert e["changed"] and e["attachments"]
        assert output_folder(config) == Path(directory) / "Canvas"
        assert display_course_name("FA26-ESTM-60210-02 Business Analytics") == "Business Analytics"
        assert display_course_name("FA26-ESTM-60219-01 Sales and Growth Hacking") == "Sales and Growth Hacking"
        f = process_files("FA26-ESTM-60210-02 Business Analytics", epub, None, config)
        assert f["baseline"]
        assert (Path(directory) / "Canvas" / "Business Analytics" / "state.json").exists()
        assert page_host(type("P", (), {"url": "https://okta.nd.edu/app/canvas/sso?SAMLRequest=secret"})()) == "okta.nd.edu"
        assert (Path(directory) / "Canvas" / "Business Analytics" / "Generated Notes" / "Page1.md").exists()
        x = Path(directory) / "Canvas" / "FAKE"
        assert readable_note_names({"OEBPS/announcements.xhtml":"x", "OEBPS/assignments.xhtml":"y"}) == {"OEBPS/announcements.xhtml":"Announcements.md", "OEBPS/assignments.xhtml":"Assignments.md"}
        assert "Back to Table of contents" not in cleanup_epub_text("Note\nBack to Table of contents\nMore")
        class FakeBody:
            def __init__(self, text): self.value = text
            def inner_text(self, timeout): return self.value
        class FakePage:
            def __init__(self, url, body): self.url, self.body = url, body
            def locator(self, selector):
                assert selector == "body"
                return FakeBody(self.body)
        canvas_body = "Download Course Content\nCurrent courses\nSales and Growth Hacking Generate ePub"
        assert not matches_export_screen(FakePage("https://okta.nd.edu/", canvas_body), "canvas.nd.edu")
        assert not matches_export_screen(FakePage("https://canvas.nd.edu/epub_exports", "Download Course Content"), "canvas.nd.edu")
        assert matches_export_screen(FakePage("https://canvas.nd.edu/epub_exports", canvas_body), "canvas.nd.edu")
        linked_test = mkepub('<a href="https://canvas.nd.edu/courses/10/files/20">CFA Reading.pdf</a>')
        regular, _ = extract_epub(linked_test)
        linked, _ = extract_epub(linked_test, preserve_links=True, canvas_export_url="https://canvas.nd.edu/epub_exports")
        assert "[CFA Reading.pdf](<https://canvas.nd.edu/courses/10/files/20>)" in list(linked.values())[0]
        assert "[CFA Reading.pdf]" not in list(regular.values())[0]
        assert safe_resource_url("/courses/10/files/20", "https://canvas.nd.edu/epub_exports") == "https://canvas.nd.edu/courses/10/files/20"
        assert safe_resource_url("../../local.epub", "https://canvas.nd.edu/epub_exports") is None
        assert safe_resource_url("javascript:alert(1)", "https://canvas.nd.edu/epub_exports") is None
        # v2.8 Obsidian internal linking and idempotency checks.
        config2 = {"vault_folder": directory, "courses": ["FA26-ESTM-60210-02 Business Analytics"]}
        linked_counts = build_all_course_links(config2)
        assert linked_counts["courses"] == 1
        home = Path(directory) / "Canvas"
        assert (home / "ESTEEM Canvas Index.md").exists()
        hub = home / "Business Analytics" / "Business Analytics.md"
        assert hub.exists()
        assert "Generated%20Notes/Page1.md" in hub.read_text(encoding="utf-8")
        generated = home / "Business Analytics" / "Generated Notes" / "Page1.md"
        assert "../Business%20Analytics.md" in generated.read_text(encoding="utf-8")
        before = generated.read_bytes()
        build_all_course_links(config2)
        assert generated.read_bytes() == before
        user_note = home / "Business Analytics" / "Generated Notes" / "My Own Note.md"
        user_note.write_text("# Private analysis\n", encoding="utf-8")
        build_all_course_links(config2)
        assert user_note.read_text(encoding="utf-8") == "# Private analysis\n"
        print("PASS: baseline, unchanged and changed ePub, attachments, readable notes, link preservation, Okta safeguards, Obsidian course graph")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--setup", action="store_true", help="Open dedicated local browser to sign in manually")
    group.add_argument("--sync", action="store_true", help="Regenerate selected courses and compare downloadable exports")
    group.add_argument("--import-export", metavar="COURSE::EPUB[::ZIP]", help="Process manually downloaded files without Playwright")
    group.add_argument("--self-test", action="store_true", help="Offline test using fake ePubs")
    group.add_argument("--organize-existing", action="store_true", help="Rename existing generated notes and unpack saved associated ZIPs, without Canvas login")
    group.add_argument("--link-existing", action="store_true", help="Build course hubs, index and internal backlinks offline; no Canvas login or note regeneration")
    ap.add_argument("--course", help="When syncing, handle only one named course (useful for a first test)")
    args = ap.parse_args()
    if args.self_test:
        self_test(); return
    config = read_config()
    if args.organize_existing:
        organize_existing(config)
    elif args.link_existing:
        print('Linking existing imported Canvas notes (offline; no sign-in)...')
        result = build_all_course_links(config)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.import_export:
        course, epub, zipfile_path = parse_import_spec(args.import_export)
        result = process_files(course, epub, zipfile_path, config)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        print("Report:", write_report([result], config))
    else:
        browser_sync(config, args.setup, args.course)

if __name__ == "__main__":
    try: main()
    except (Exception, KeyboardInterrupt) as exc:
        print("ERROR:", exc, file=sys.stderr)
        sys.exit(1)
