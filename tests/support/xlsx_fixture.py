from io import BytesIO
import sys
from zipfile import ZipFile


def xlsx(path, cells, *, merges='', target='worksheets/board.xml', prefix='', chart=False):
    sheet = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    chart_sheet = '<sheet name="时长图" sheetId="4" r:id="c"/>' if chart else ''
    chart_rel = f'<Relationship Id="c" Type="{rel}/chartsheet" Target="chartsheets/chart.xml"/>' if chart else ''
    with ZipFile(path, 'w') as book:
        if chart:
            book.writestr('xl/chartsheets/chart.xml', f'<chartsheet xmlns="{sheet}"/>')
        book.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                      'spreadsheetml.sheet.main+xml"/></Types>')
        book.writestr('xl/workbook.xml', f'<workbook xmlns="{sheet}" xmlns:r="{rel}"><sheets>{chart_sheet}'
                      '<sheet name="分镜" sheetId="2" r:id="b"/><sheet name="道具" sheetId="1" r:id="a"/>'
                      '<sheet name="内部" sheetId="3" state="veryHidden" r:id="h"/></sheets></workbook>')
        book.writestr('xl/_rels/workbook.xml.rels',
                      '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                      f'<Relationship Id="a" Type="{rel}/worksheet" Target="/xl/worksheets/items.xml"/>'
                      f'<Relationship Id="h" Type="{rel}/worksheet" Target="worksheets/hidden.xml"/>'
                      f'<Relationship Id="b" Type="{rel}/worksheet" Target="{target}"/>'
                      f'<Relationship Id="s" Type="{rel}/sharedStrings" Target="sharedStrings.xml"/>{chart_rel}</Relationships>')
        book.writestr('xl/sharedStrings.xml', f'<sst xmlns="{sheet}"><si><r><t>0</t></r><r><t>7</t></r></si></sst>')
        items = '<row r="12"><c r="B12" t="str"><v>钥匙</v></c></row>' if cells else ''
        for name, rows in [('board', cells), ('items', items), ('hidden', '<row r="1"><c r="A1"><v>99</v></c></row>')]:
            book.writestr(f'xl/worksheets/{name}.xml', f'{prefix}<worksheet xmlns="{sheet}"><sheetData>{rows}</sheetData>'
                          f'{merges if name == "board" else ""}</worksheet>')


if __name__ == '__main__':
    data = BytesIO()
    xlsx(data, sys.stdin.read(), chart=True)
    sys.stdout.buffer.write(data.getvalue())
