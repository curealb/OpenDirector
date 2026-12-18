"""Compatibility re-export; DOCX reading lives in the shared media module."""
from opendirector.media.docx import DOCX_MAX_BYTES, DOCX_MIME, read_docx

__all__ = ['DOCX_MAX_BYTES', 'DOCX_MIME', 'read_docx']
