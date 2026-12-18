from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile


def picture(placement='inline', source='embed'):
    return (f'<w:drawing xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<wp:{placement}><a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip r:{source}="rId1"/>'
            f'</pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:{placement}></w:drawing>')


def docx_bytes(body, *, prefix='', encoding='utf-8', nested=False, cp437_extra_without_utf8_flag=False):
    override = ('<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
                'officedocument.wordprocessingml.document.main+xml"/>')
    if nested:
        override = f'<Group>{override}</Group>'
    document = (prefix + '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body>{body}</w:body></w:document>')
    buffer = BytesIO()
    with ZipFile(buffer, 'w', ZIP_DEFLATED) as package:
        package.writestr('[Content_Types].xml',
                         f'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">{override}</Types>')
        package.writestr('word/document.xml', document.encode(encoding))
        if cp437_extra_without_utf8_flag:
            package.writestr('legacy-X-note.txt', 'legacy attachment')
    data = buffer.getvalue()
    if cp437_extra_without_utf8_flag:
        return data.replace(b'legacy-X-note.txt', 'legacy-é-note.txt'.encode('cp437'))
    return data


if __name__ == '__main__':
    import json
    import sys

    options = json.loads(sys.stdin.buffer.read())
    if options.pop('append_picture', False):
        options['body'] += f'<w:p><w:r>{picture()}</w:r></w:p>'
    sys.stdout.buffer.write(docx_bytes(**options))
