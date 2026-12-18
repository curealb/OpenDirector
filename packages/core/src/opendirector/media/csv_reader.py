"""Read small CSV assets as strings with physical source line ranges."""
import csv
import io
import json

from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.projects import ProjectError


MAX_BYTES = 64 * 1024


def _check_limit(size):
    if size > MAX_BYTES:
        raise ProjectError(contract_text('csv_limit'), 413, code='csv_limit')


def read_csv(stream, size):
    _check_limit(size)
    try:
        text = stream.read().decode('utf-8-sig')
    except UnicodeDecodeError as error:
        raise ProjectError(contract_text('csv_encoding'), 422, code='csv_encoding') from error
    if any(ord(c) < 32 and c not in '\r\n\t' for c in text):
        raise ProjectError(contract_text('csv_invalid'), 422, code='csv_invalid')

    reader = csv.reader(io.StringIO(text, newline=''), strict=True)
    records = []
    output_size = len(b'{"records": []}')
    start = 1
    try:
        for fields in reader:
            record = {'startLine': start, 'endLine': reader.line_num, 'fields': fields}
            output_size += len(json.dumps(record, ensure_ascii=False).encode()) + (2 if records else 0)
            _check_limit(output_size)
            records.append(record)
            start = reader.line_num + 1
    except csv.Error as error:
        raise ProjectError(contract_text('csv_invalid'), 422, code='csv_invalid') from error
    if not any(field.strip() for record in records for field in record['fields']):
        raise ProjectError(contract_text('csv_empty'), 422, code='csv_empty')
    return {'records': records}
