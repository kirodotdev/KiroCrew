"""Bounded, local parser reuse after the ordinary native read authorization.

This is an optional library seam, not a Crew MCP or Dashboard identity grant.
Never install dependencies, import from the workspace, or open an owner API.
"""
from __future__ import annotations

import time
import zipfile
from pathlib import Path
from typing import Callable
from .coverage import OFFICE_VARIANTS, CREW_PREVIEW
from .formats import _regular

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TEXT = 256_000
MAX_PDF_PAGES = 200
PDF_SECONDS = 30.0
WORKBOOK_SECONDS = 15.0
MAX_XML_BYTES = 8 * 1024 * 1024
MAX_EXPANDED_BYTES = 16 * 1024 * 1024
MAX_MEMBERS = 4096


class DocumentReadError(RuntimeError):
    pass


def _admit_office(handle, size: int, required_part: str | None = None) -> None:
    # Reuse Crew's central-directory guard BEFORE zipfile allocates entries.
    # Only text XML is parsed by the Crew routines; large media are not inflated.
    from kiro_crew.zip_vet import TAIL_WINDOW, vet_zip_inventory_bytes, ZipInventoryRejected
    try:
        handle.seek(max(0, size - TAIL_WINDOW))
        vet_zip_inventory_bytes(handle.read(TAIL_WINDOW), max_members=MAX_MEMBERS)
        handle.seek(0)
        with zipfile.ZipFile(handle) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_MEMBERS or len({x.filename.casefold() for x in entries}) != len(entries):
                raise DocumentReadError('Office archive inventory exceeds limits or contains duplicate members')
            if required_part and required_part not in {x.filename for x in entries}:
                raise DocumentReadError('Office variant missing expected XML part; format mismatch')
            # Relationship targets can use non-XML filenames. Bound all declared
            # expanded bytes as well, including media, before calling the parser.
            if sum(x.file_size for x in entries) > MAX_EXPANDED_BYTES:
                raise DocumentReadError('Office archive exceeds 16 MiB expansion budget')
            # Bound total XML expansion independently of media and parser output.
            if sum(x.file_size for x in entries if x.filename.lower().endswith(('.xml', '.rels'))) > MAX_XML_BYTES:
                raise DocumentReadError('Office XML exceeds 8 MiB expansion budget')
    except (ZipInventoryRejected, zipfile.BadZipFile) as exc:
        raise DocumentReadError('Office archive rejected by inventory validation') from exc
    finally:
        handle.seek(0)


def extract_document(path: Path, check: Callable[[], None]) -> tuple[str, str]:
    """Extract a bounded preview using Crew's existing parsers and one open file.

    Return text and a coverage notice. The caller pages the extracted lines,
    not the original layout; repeated calls are fresh reads, not snapshots.
    The shared regular-file guard also prevents blocking on a substituted FIFO.
    """
    suffix = path.suffix.lower()
    if suffix not in CREW_PREVIEW:
        raise DocumentReadError('document mode supports PDF and XML-based Word, Excel and PowerPoint previews; legacy/binary formats need another authorized reader')
    canonical = OFFICE_VARIANTS.get(suffix, suffix)
    variant = canonical != suffix
    check()
    with _regular(path) as (handle, size):
        if size > MAX_FILE_BYTES:
            raise DocumentReadError('document requires a regular file of at most 64 MiB')
        head = handle.read(5)
        handle.seek(0)
        if not head.startswith(b'%PDF-' if suffix == '.pdf' else b'PK\x03\x04'):
            raise DocumentReadError('document format does not match its extension')
        try:
            # Use the installed Crew interpreter's package only; no external API,
            # no sys.path alterations, and no fallback to a less safe parser.
            from kiro_crew.security import is_sensitive_path
            if is_sensitive_path(str(path)):
                raise DocumentReadError('Crew sensitive path protection refused document')
            if suffix == '.pdf':
                from kiro_crew.pdf_extract import extract_pdf_segments
                outcome = extract_pdf_segments(handle, max_chars=MAX_TEXT+1,
                    max_pages=MAX_PDF_PAGES, deadline=time.monotonic()+PDF_SECONDS)
                if outcome.failure is not None:
                    raise DocumentReadError('Crew PDF extraction failed: '+str(outcome.failure))
                text = '\n'.join(f'--- {label} ---\n{part}' for label, part in outcome.segments)
                truncated = outcome.truncated or len(text)>MAX_TEXT
                notice = f'PDF text layer; {outcome.pages} pages inspected; no OCR or layout rendering.'
            else:
                required = {'.docx':'word/document.xml', '.xlsx':'xl/workbook.xml', '.pptx':'ppt/presentation.xml'}
                _admit_office(handle, size, required.get(canonical) if variant else None)
                if canonical == '.xlsx':
                    from kiro_crew.workbook_rows import read_workbook_rows
                    # The host's existing read-only row walker is shared by
                    # Knowledge and file grep. Do not invoke Dashboard HTTP
                    # or instantiate two workbooks to obtain formula caches.
                    try:
                        walk = read_workbook_rows(handle,
                            deadline=time.monotonic()+WORKBOOK_SECONDS,
                            max_chars=MAX_TEXT, separator='\t', stride=16,
                            labels_count=True, collapse_whitespace=True,
                            keep_blanks=True, max_members=MAX_MEMBERS,
                            max_expanded_bytes=MAX_EXPANDED_BYTES)
                    except ImportError:
                        raise
                    except Exception as exc:
                        raise DocumentReadError('Crew workbook extraction failed') from exc
                    if walk.failure is not None:
                        raise DocumentReadError('Crew workbook extraction failed') from walk.failure
                    text = '\n'.join(f'{label}: {cells}' for label, cells in walk.rows)
                    truncated = walk.cut or len(text)>MAX_TEXT
                    notice = (f'XLSX cached values preview; {walk.sheets} sheets reached; '
                              'sheet and row labels, tab-separated cells, whitespace folded; '
                              'blank cells retained before later values; formula source and recalculation unavailable; '
                              'uncached formulas may appear blank.')
                elif canonical == '.pptx':
                    from kiro_crew.doc_parser import extract_slides
                    slides = extract_slides(str(path), max_chars=MAX_TEXT+1, fileobj=handle, strict=True,
                        **({'filename': 'document.pptx'} if variant else {}))
                    text = '\n'.join(f'--- Slide {num} ---\n{part}' for num,part in slides)
                    # Crew's slide reader may overshoot its text budget by one slide.
                    truncated = len(text)>MAX_TEXT
                    notice = 'PPTX text preview; slide labels are original slide numbers; no layout or image interpretation.'
                else:
                    from kiro_crew.doc_parser import extract_text
                    text = extract_text(str(path), max_chars=MAX_TEXT+1, fileobj=handle,
                        **({'filename': 'document.docx'} if variant else {}))
                    truncated = len(text)>MAX_TEXT
                    notice = 'DOCX text preview; Crew internal paragraph/table limits may omit content; no page layout or image interpretation.'
        except ImportError as exc:
            raise DocumentReadError('installed Crew document parser or dependency unavailable') from exc
        except DocumentReadError:
            raise
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            raise DocumentReadError('Crew document parser refused or failed') from exc
        if variant:
            notice = f'{suffix.upper()} via Crew {canonical.upper()} XML preview; macros/add-ins not executed. ' + notice
        check()
    if not isinstance(text, str) or not text.strip():
        raise DocumentReadError('no extractable text (empty, scanned, unsupported or refused document)')
    if truncated:
        notice += ' [extraction truncated by document budget; content beyond preview not available in this mode]'
    return text[:MAX_TEXT], notice
