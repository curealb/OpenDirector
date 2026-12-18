"""Read sparse cells from small XLSX assets without evaluating formulas."""
import json
import math
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
import zlib

from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.projects import ProjectError
from opendirector.media.office_xml import read_xml_part


S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'
TYPES = '{http://schemas.openxmlformats.org/package/2006/content-types}'
MAIN = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml'
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
MAX_BYTES = 8 * 1024 * 1024
MAX_OUTPUT = 65536


def _check_limit(size, limit):
    if size > limit:
        raise ProjectError(contract_text('xlsx_limit'), 413, code='xlsx_limit')


def _part(book, path, tag):
    root = read_xml_part(book, path, 4 * 1024 * 1024, 'xlsx_limit')
    if root.tag != tag:
        raise ValueError('Unexpected part')
    return root


def _text(item):
    return ''.join(t.text or '' for t in item.findall(S + 't') + item.findall(f'{S}r/{S}t'))


def _value(cell, strings):
    kind = cell.get('t', 'n')
    if kind == 'inlineStr':
        inline = cell.find(S + 'is')
        return _text(inline) if inline is not None else None
    raw = cell.findtext(S + 'v')
    if not raw:
        return None
    if kind == 's' and raw.isdecimal():
        return strings[int(raw)]
    if kind in ('str', 'd', 'e'):
        return raw
    if kind == 'b' and raw in ('0', '1'):
        return raw == '1'
    if kind == 'n' and re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?', raw):
        number = int(raw) if raw.lstrip('+-').isdecimal() else float(raw)
        if math.isfinite(number):
            return number
    raise ValueError('Invalid cell value')


def _address(ref):
    match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})', ref)
    if not match or (len(match[1]) == 3 and match[1] > 'XFD') or int(match[2]) > 1048576:
        raise ValueError('Invalid coordinate')
    return ref


def _sheets(book):
    types = _part(book, '[Content_Types].xml', TYPES + 'Types')
    content_type = {e.get('PartName'): e.get('ContentType') for e in types.findall(TYPES + 'Override')}
    defaults = {e.get('Extension'): e.get('ContentType') for e in types.findall(TYPES + 'Default')}
    if content_type.get('/xl/workbook.xml', defaults.get('xml')) != MAIN:
        raise ValueError('Not an XLSX workbook')
    workbook = _part(book, 'xl/workbook.xml', S + 'workbook')
    rels = _part(book, 'xl/_rels/workbook.xml.rels', REL + 'Relationships')
    paths, shared = {}, None
    for rel in rels.findall(REL + 'Relationship'):
        kind = rel.get('Type')
        if kind not in (R + '/worksheet', R + '/chartsheet', R + '/sharedStrings'):
            continue
        path = rel.attrib['Target'].removeprefix('/xl/')
        if (rel.get('TargetMode', 'Internal') != 'Internal' or '..' in path
                or not re.fullmatch(r'[\w.-]+(?:/[\w.-]+)*', path)):
            raise ValueError('Unsupported relationship')
        if kind == R + '/sharedStrings':
            if shared:
                raise ValueError('Duplicate shared string table')
            shared = 'xl/' + path
        else:
            if rel.attrib['Id'] in paths:
                raise ValueError('Duplicate relationship')
            paths[rel.attrib['Id']] = ('xl/' + path, kind)

    strings = [_text(item) for item in _part(book, shared, S + 'sst').findall(S + 'si')] if shared else []
    sheets, seen = [], set()
    cell_bytes = 0
    for sheet in workbook.findall(f'{S}sheets/{S}sheet'):
        name = sheet.attrib['name']
        path, kind = paths[sheet.attrib[f'{{{R}}}id']]
        if path in seen or not name or sheet.get('state', 'visible') not in ('visible', 'hidden', 'veryHidden'):
            raise ValueError('Invalid worksheet')
        seen.add(path)
        if kind == R + '/chartsheet':
            _part(book, path, S + 'chartsheet')
            continue
        if sheet.get('state', 'visible') != 'visible':
            sheets.append({'name': name, 'hidden': True})
            continue
        root = _part(book, path, S + 'worksheet')
        cells = {}
        for cell in root.iterfind(f'{S}sheetData/{S}row/{S}c'):
            address = _address(cell.attrib['r'])
            if address in cells:
                raise ValueError('Duplicate cell')
            value = _value(cell, strings)
            if cell.find(S + 'f') is not None:
                value = {'cached': value}
            elif value is None or value == '':
                continue
            cell_bytes += len(address) + len(json.dumps(value, ensure_ascii=False).encode())
            _check_limit(cell_bytes, MAX_OUTPUT)
            cells[address] = value
        merges = []
        for merge in root.iterfind(f'{S}mergeCells/{S}mergeCell'):
            start, end = merge.attrib['ref'].split(':')
            merges.append(_address(start) + ':' + _address(end))
        sheets.append({'name': name, 'cells': cells, 'merges': merges})
    if not any(sheet.get('cells') for sheet in sheets):
        raise ProjectError(contract_text('xlsx_empty'), 422, code='xlsx_empty')
    result = {'sheets': sheets}
    _check_limit(len(json.dumps(result, ensure_ascii=False).encode()), MAX_OUTPUT)
    return result


def read_xlsx(stream, size):
    _check_limit(size, MAX_BYTES)
    try:
        with ZipFile(stream) as book:
            entries = book.infolist()
            _check_limit(len(entries), 1024)
            _check_limit(sum(entry.file_size for entry in entries), MAX_BYTES)
            if len(entries) != len(set(book.namelist())) or any(e.flag_bits & 1 for e in entries):
                raise ValueError('Ambiguous or encrypted workbook')
            return _sheets(book)
    except (BadZipFile, EOFError, ValueError, LookupError, NotImplementedError,
            OverflowError, ET.ParseError, zlib.error) as error:
        raise ProjectError(contract_text('xlsx_invalid'), 422, code='xlsx_invalid') from error
