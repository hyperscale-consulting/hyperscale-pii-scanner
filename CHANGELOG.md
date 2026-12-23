# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.1] - 2026-12-23

### Security

- pypdf is now 7.2.x, which fixes CVE-2026-150312: a crafted character map in a
  PDF could use a lot of memory. The work limits were checked against it.

### Fixed

- PDF text has fewer spaces inside words, as pypdf 7.2 places words better.

## [0.4.0] - 2026-12-22

### Security

- `extract_text` could be held for minutes by a crafted Excel or Word file of a
  few KB. The parts of both are now checked before openpyxl or python-docx reads
  them, and those get a copy holding only what passed. New limits: 64 MB of
  unpacked XML, 2,000,000 XML elements, 5,000 parts, and 16,777,216 characters
  or 1,000,000 cells or paragraphs of text read. See the README.
- Reading a Word file no longer takes time that grows with the square of its
  rows, cells, tables, tabs, or sections sharing a header.
- A crafted PDF of a few KB could do the same, by drawing one form or naming one
  font very many times, or use GBs of memory. The work of page content, forms and
  fonts is now limited over the whole file, in place of the limit of 32 MB of
  page content, and so are the fonts a page holds at once.
- Error messages and tracebacks from `extract_text` no longer hold text from
  the file. openpyxl's warnings and pypdf's log, which can, are turned off for
  the whole process.

### Added

- `Segment.sheet` and `Segment.cell`: for Excel, the sheet's position in the
  workbook and the cell's coordinate. `ExtractedText.segment_at(offset)` returns
  the segment that `locate` labels.

### Changed

- A workbook is refused if a sheet it lists is missing from the file or saved as
  "Strict Open XML". Both were passed over in silence.
- openpyxl is pinned to 3.1.5 and pypdf held to 7.1.x, as the checks follow
  their internals.

### Fixed

- Excel cells outside the size a sheet declares, in rows out of order, or with a
  repeated coordinate are read. They were left out in silence.
- A number too large to be a date, in an Excel cell formatted as a date, is read.
  It read as `#VALUE!`, so an NHS number there was missed.
- Word text in tracked insertions and moves, and in content controls, smart tags
  and simple fields within a paragraph, is read. It was left out in silence.
- A PDF page that draws more than 5,000 forms is read in full or refused. The rest
  were left out in silence.
- Word tables with rows or cells inside content controls are read. They made the
  whole document unreadable.

## [0.3.0] - 2026-11-19

### Added

- `extract_text(kind="pdf")` reads a PDF's text layer with pypdf (now in the
  `documents` extra, with its `crypto` extra for AES), one segment per page
  labelled `page N`. A password, a non-PDF file, more than 1,000 pages or
  more than 32 MB of page content raise `ValueError`.
- `ExtractedText.pages_without_text`: the pages of a PDF with no letter or
  digit in their extracted text (a scan, say). Empty for Word and Excel.
- `hyperscale.pii_scanner.testing.pdf_bytes` builds small PDFs in code for
  tests.

## [0.2.0] - 2026-10-13

### Added

- `scan(kinds=...)` to limit the kinds reported. An excluded kind cannot hide
  an overlapping hit of a kept kind.
- `placeholder_patterns_from_examples` builds placeholder patterns from example
  tokens, one pattern per shape, as the platform guide describes.

### Changed

- Honorifics (`Mr`, `Mrs`, `Ms`, `Miss`, `Mx`, `Dr`, `Prof`) no longer rescue a
  hit from allowlist or placeholder suppression: `Ms MOTHER2SN` is dropped.
- Model spans that run across a line break are split into one span per line,
  so a header glued to the next line no longer defeats suppression.
- Organisation spans that are an all-caps acronym of six letters or fewer, or
  a whole heading-like line of six words or fewer with no organisation word in
  it, are dropped before overlap resolution. Letterhead lines such as
  `Westfield Medical Practice` are still reported.
- A dotted numeric date (`13.07.2026`) needs a four-digit year, so paragraph
  references such as `6.2.10` are no longer dates. After a date-of-birth label
  a dotted two-digit year (`DOB 14.3.19`) is still accepted.
- Corpus: honorific, heading, acronym and paragraph-reference cases added to
  the expert report; measured organisation precision on the corpus rose from
  0.40 to 0.67 and overall precision from 0.84 to 0.91.
- README documents per-worker memory for multi-process servers.

## [0.1.0] - 2026-10-12

### Added

- `scan`, `redact`, `Hit`, `HitKind`, `configure`, `scanner_version`.
- UK recognisers: dates, date of birth, ages, postcodes, National Insurance
  numbers, case references; Presidio's NHS, GB phone, email (offline) and URL
  recognisers.
- GeoNames-derived UK gazetteer reported as `location`.
- Optional `documents` extra with `extract_text` for .docx and .xlsx.
- Vendored `en_core_web_md` 3.8.0; pinned presidio-analyzer 2.2.364 and spaCy 3.8.16.
