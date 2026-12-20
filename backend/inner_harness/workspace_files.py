"""Fixed worker for bounded workspace text operations.

Executed in the same process scope as Python tools. Never evaluates arguments
as code. Paths use a portable, workspace-relative syntax.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile


MAX_TEXT_BYTES = 1024 * 1024
MAX_SCAN_ENTRIES = 2000
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024
MAX_DOCUMENT_EXPANDED_BYTES = 128 * 1024 * 1024
RESERVED = re.compile(r'^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', re.I)


class FileProblem(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def checked_path(root, value):
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise FileProblem('invalid_path', 'Expected a workspace-relative path')
    if value == '.':
        parts = []
    else:
        parts = value.replace('\\', '/').split('/')
        for part in parts:
            if (not part or part in ('.', '..') or part.lower() in ('.git', '.executions')
                    or part.endswith((' ', '.')) or RESERVED.match(part)
                    or any(ord(c) < 32 or c in ':*?"<>|' for c in part)):
                raise FileProblem('invalid_path', 'Unsafe or unsupported workspace path')
    path = root
    for part in [None] + parts:
        if part is not None:
            path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400):
            raise FileProblem('invalid_path', 'Links and junctions cannot be accessed')
    return path


def read_bytes(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise FileProblem('unsupported_file', 'Expected a regular file with a single link')
    with path.open('rb') as source:
        actual = os.fstat(source.fileno())
        if not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
            raise FileProblem('unsupported_file', 'Expected a regular file with a single link')
        raw = source.read(MAX_TEXT_BYTES + 1)
    if len(raw) > MAX_TEXT_BYTES:
        raise FileProblem('file_too_large', 'Text file exceeds 1 MiB; use Python for ranged or binary processing')
    return raw


def decode_text(raw):
    if b'\x00' in raw:
        raise FileProblem('unsupported_file', 'Expected a UTF-8 text file')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        raise FileProblem('unsupported_file', 'Expected a UTF-8 text file')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def list_dir(root, path, offset, limit, output_limit):
    entries = []
    count = 0
    with os.scandir(str(path)) as iterator:
        for entry in iterator:
            count += 1
            if count > MAX_SCAN_ENTRIES:
                raise FileProblem('directory_too_large', 'Directory exceeds 2000 entries; narrow the path')
            try:
                checked_path(root, (path / entry.name).relative_to(root).as_posix())
                info = (path / entry.name).lstat()
                if stat.S_ISDIR(info.st_mode):
                    kind = 'directory'
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    kind = 'file'
                else:
                    continue
                entries.append({'name': entry.name, 'type': kind,
                                'bytes': info.st_size if kind == 'file' else None})
            except (FileProblem, OSError):
                continue
    entries.sort(key=lambda row: (row['type'] != 'directory', row['name'].casefold(), row['name']))
    selected = []
    remaining = max(0, output_limit - 256)
    for entry in entries[offset:offset+limit]:
        remaining -= len(json.dumps(entry, ensure_ascii=False).encode('utf-8')) + 2
        if remaining < 0:
            break
        selected.append(entry)
    if offset < len(entries) and not selected:
        raise FileProblem('output_limit', 'Directory entry exceeds the output budget')
    end = offset + len(selected)
    return {'entries': selected, 'total': len(entries), 'offset': offset,
            'nextOffset': end if end < len(entries) else None}


def search_files(root, path, query, limit, output_limit):
    matches = []
    remaining = max(0, output_limit - 256)
    scanned = 0
    skipped = 0
    directories = [path] if path.is_dir() else []
    pending = [path] if path.is_file() else []
    while directories or pending:
        if scanned >= MAX_SCAN_ENTRIES:
            return {'matches': matches, 'truncated': True, 'scanned': scanned, 'skipped': skipped}
        if pending:
            candidate = pending.pop()
            try:
                text = decode_text(read_bytes(candidate))
            except (FileProblem, OSError):
                skipped += 1
                continue
            for number, line in enumerate(text.splitlines(), 1):
                hit = line.find(query)
                if hit >= 0:
                    match = {'path': candidate.relative_to(root).as_posix(), 'line': number,
                             'text': line[max(0, hit-120):hit+len(query)+120]}
                    remaining -= len(json.dumps(match, ensure_ascii=False).encode('utf-8')) + 2
                    if remaining < 0:
                        return {'matches': matches, 'truncated': True, 'scanned': scanned, 'skipped': skipped}
                    matches.append(match)
                    if len(matches) >= limit:
                        return {'matches': matches, 'truncated': True, 'scanned': scanned, 'skipped': skipped}
            continue
        current = directories.pop()
        with os.scandir(str(current)) as iterator:
            for entry in iterator:
                scanned += 1
                if scanned > MAX_SCAN_ENTRIES:
                    return {'matches': matches, 'truncated': True, 'scanned': scanned, 'skipped': skipped}
                candidate = current / entry.name
                try:
                    checked_path(root, candidate.relative_to(root).as_posix())
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(candidate)
                    elif entry.is_file(follow_symlinks=False):
                        pending.append(candidate)
                except (FileProblem, OSError):
                    skipped += 1
    return {'matches': matches, 'truncated': False, 'scanned': scanned, 'skipped': skipped}


def write_text(path, raw, original):
    if len(raw) > MAX_TEXT_BYTES:
        raise FileProblem('file_too_large', 'Resulting file exceeds 1 MiB')
    # Prepare the replacement in the same directory; compare contents again just
    # before replacing. Preserve file permissions where the platform allows.
    fd, temporary = tempfile.mkstemp(prefix='.forge-write-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as target:
            target.write(raw)
            target.flush()
            os.fsync(target.fileno())
        if original is None:
            try:
                if os.name == 'nt':
                    # Windows rename fails if the destination already exists.
                    os.rename(temporary, str(path))
                else:
                    os.link(temporary, str(path))
            except FileExistsError:
                raise FileProblem('conflict', 'File already exists; read it and supply its SHA256')
        else:
            os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
            if read_bytes(path) != original:
                raise FileProblem('conflict', 'File changed; read it again before editing')
            os.replace(temporary, str(path))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def document_parts(source, extension, sheet_name, start, limit):
    """Return document units lazily with their type and total count."""
    if extension == '.docx':
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        from docx.oxml.ns import qn
        document = Document(source)
        blocks = [node for node in document.element.body
                  if node.tag in (qn('w:p'), qn('w:tbl'))]
        def block_text(node):
            if node.tag == qn('w:p'):
                return 'paragraph', Paragraph(node, document).text
            table = Table(node, document)
            return 'table', '\n'.join(' | '.join(cell.text for cell in row.cells) for row in table.rows)
        return {}, len(blocks), (block_text(node) for node in blocks[start-1:start-1+limit])
    if extension == '.pptx':
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
        presentation = Presentation(source)
        def shape_text(shapes):
            for shape in shapes:
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    yield from shape_text(shape.shapes)
                elif shape.has_text_frame:
                    yield shape.text
                elif shape.has_table:
                    yield from (' | '.join(cell.text for cell in row.cells) for row in shape.table.rows)
        return {}, len(presentation.slides), (
            ('slide', '\n'.join(shape_text(presentation.slides[i].shapes)))
            for i in range(start-1, min(start-1+limit, len(presentation.slides))))
    if extension == '.xlsx':
        import openpyxl
        book = openpyxl.load_workbook(source, read_only=True, data_only=False, keep_links=False)
        names = book.sheetnames
        if not names or (sheet_name is not None and sheet_name not in names):
            book.close()
            raise FileProblem('sheet_not_found', 'Choose an existing worksheet')
        sheet = book[sheet_name or names[0]]
        # Excel can declare enormous empty dimensions. Bound the columns,
        # and return formulas as stored, without running calculations.
        total = sheet.max_row
        columns = sheet.max_column
        metadata = {'sheet': sheet.title, 'sheetNames': names[:50], 'sheetCount': len(names),
                    'columnsTruncated': columns is None or columns > 100, 'maxColumns': 100,
                    'formulaMode': 'stored formulas'}
        def rows():
            try:
                if total is None or start <= total:
                    for row in sheet.iter_rows(min_row=start, max_row=min(start+limit-1, total) if total is not None else start+limit-1,
                                               max_col=min(columns or 100, 100), values_only=True):
                        yield 'row', ' | '.join('' if cell is None else str(cell) for cell in row)
            finally:
                book.close()
        return metadata, total, rows()
    if extension == '.pdf':
        from pypdf import PdfReader
        pdf = PdfReader(source)
        if pdf.is_encrypted:
            raise FileProblem('encrypted_document', 'Encrypted PDFs are not supported')
        count = len(pdf.pages)
        return {'textOnly': True}, count, (
            ('page', pdf.pages[i].extract_text() or '')
            for i in range(start-1, min(start-1+limit, count)))
    raise FileProblem('unsupported_document', 'Expected a DOCX, XLSX, PPTX or PDF file')


def read_document(path, args, output_limit):
    extension = path.suffix.lower()
    if extension not in ('.docx', '.xlsx', '.pptx', '.pdf'):
        raise FileProblem('unsupported_document', 'Expected a DOCX, XLSX, PPTX or PDF file')
    if 'sheet' in args and extension != '.xlsx':
        raise FileProblem('invalid_arguments', 'sheet applies to XLSX only')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise FileProblem('unsupported_file', 'Expected a regular file with a single link')
    start, limit = args.get('start_unit', 1), args.get('max_units', 5)
    offset = args.get('start_char', 0)
    if offset:
        limit = 1
    with path.open('rb') as source:
        actual = os.fstat(source.fileno())
        if not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
            raise FileProblem('unsupported_file', 'Expected a regular file with a single link')
        if actual.st_size > MAX_DOCUMENT_BYTES:
            raise FileProblem('file_too_large', 'Document exceeds the 64 MiB reading limit')
        try:
            if extension != '.pdf':
                with zipfile.ZipFile(source) as archive:
                    members = archive.infolist()
                    if len(members) > 10000 or sum(member.file_size for member in members) > MAX_DOCUMENT_EXPANDED_BYTES:
                        raise FileProblem('document_too_large', 'Document expansion exceeds the reading limit')
                source.seek(0)
            metadata, total, parts = document_parts(source, extension, args.get('sheet'), start, limit)
            result = dict(metadata, format=extension[1:], totalUnits=total, startUnit=start,
                          units=[], nextUnit=None)
            available = output_limit - len(json.dumps(result, ensure_ascii=False).encode('utf-8')) - 256
            try:
                for index, (kind, text) in enumerate(parts, start):
                    if available < 256:
                        result['nextUnit'] = index
                        break
                    if offset > len(text):
                        raise FileProblem('invalid_arguments', 'start_char exceeds unit length')
                    # Conservative allowance for JSON escaping, per-unit
                    # continuation keeps long paragraphs or tables readable.
                    allowance = min(6000, max(4, (available-192)//6))
                    chunk = text[offset:offset+allowance]
                    while len(chunk.encode('utf-8')) > allowance:
                        chunk = chunk[:max(1, len(chunk)//2)]
                        if len(chunk) == 1:
                            break
                    end = offset + len(chunk)
                    unit = {'index': index, 'kind': kind, 'text': chunk, 'startChar': offset,
                            'totalChars': len(text), 'nextChar': end if end < len(text) else None}
                    if end < len(text):
                        result['nextUnit'] = index
                    else:
                        result['nextUnit'] = index+1 if total is None or index < total else None
                    result['units'].append(unit)
                    available -= len(json.dumps(unit, ensure_ascii=False).encode('utf-8')) + 2
                    if end < len(text):
                        break
                    offset = 0
                else:
                    if total is None and len(result['units']) < limit:
                        result['nextUnit'] = None
                if not result['units'] and result['nextUnit'] is not None:
                    raise FileProblem('output_limit', 'Document metadata exceeds the output budget')
            finally:
                close = getattr(parts, 'close', None)
                if close:
                    close()
            return result
        except FileProblem:
            raise
        except ImportError:
            raise FileProblem('missing_dependency', 'Required document-reading library is missing')
        except OSError:
            raise
        except Exception:
            raise FileProblem('invalid_document', 'Document could not be parsed; check format or encryption')


def operate(root, name, arguments, output_limit):
    path = checked_path(root, arguments['path'])
    if name == 'list_dir':
        return list_dir(root, path, arguments.get('offset', 0), arguments.get('limit', 100), output_limit)
    if name == 'search_files':
        if not path.exists():
            raise FileNotFoundError()
        return search_files(root, path, arguments['query'], arguments.get('limit', 50), output_limit)
    if name == 'read_document':
        return read_document(path, arguments, output_limit)
    if name == 'read_file':
        raw = read_bytes(path)
        text = decode_text(raw)
        lines = text.splitlines(True)
        start = arguments.get('start_line', 1)
        limit = arguments.get('max_lines', 200)
        selected = lines[start-1:start-1+limit]
        # Reserve framing and worst case JSON escaping. Long lines require
        # a separate ranged script because line-based pagination cannot split them.
        allowance = max(1, (output_limit - 512) // 6)
        used = 0
        count = 0
        for line in selected:
            used += len(line.encode('utf-8'))
            if used > allowance:
                break
            count += 1
        selected = selected[:count]
        if not selected and start <= len(lines):
            raise FileProblem('line_too_large', 'Line exceeds the output budget; use ranged Python reading')
        end = start + len(selected) - 1
        return {'text': ''.join(selected), 'sha256': sha(raw), 'bytes': len(raw),
                'totalLines': len(lines), 'startLine': start, 'endLine': end,
                'nextLine': end+1 if end < len(lines) else None}
    exists = path.exists()
    expected = arguments.get('expected_sha256')
    original = read_bytes(path) if exists else None
    if (exists and expected != sha(original)) or (not exists and expected is not None):
        raise FileProblem('conflict', 'File identity changed; read it again or choose a new path')
    if name == 'edit_file':
        if original is None:
            raise FileProblem('conflict', 'File is missing; read it again')
        text = decode_text(original)
        old = arguments['old_text']
        if text.count(old) != 1:
            raise FileProblem('conflict', 'Exact old_text must occur once; read and narrow the edit')
        new = text.replace(old, arguments['new_text'], 1)
    else:
        new = arguments['text']
    raw = new.encode('utf-8')
    write_text(path, raw, original)
    return {'path': arguments['path'], 'sha256': sha(raw), 'bytes': len(raw), 'created': not exists}


def run(root, name, arguments, output_limit):
    try:
        value = operate(Path(root), name, arguments, output_limit)
        encoded = json.dumps({'fileResult': value}, ensure_ascii=False)
        if len(encoded.encode('utf-8')) + 1 > output_limit:
            raise FileProblem('output_limit', 'Request a smaller result limit or narrower directory')
        print(encoded)
    except FileProblem as error:
        print(json.dumps({'error': {'kind': error.kind, 'message': str(error)}}))
    except OSError:
        print(json.dumps({'error': {'kind': 'file_unavailable',
                                    'message': 'File or directory is missing, inaccessible or could not be updated'}}))
