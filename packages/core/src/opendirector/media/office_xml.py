from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED

from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.projects import ProjectError


class _DocumentTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError('Unexpected DTD')


def read_xml_part(package, name, limit, limit_code):
    entry = package.getinfo(name)
    if entry.file_size > limit:
        raise ProjectError(contract_text(limit_code), 413, code=limit_code)
    if entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or entry.flag_bits & 1:
        raise ValueError('Unsupported ZIP entry')
    return ET.fromstring(package.read(entry), parser=ET.XMLParser(target=_DocumentTree()))
