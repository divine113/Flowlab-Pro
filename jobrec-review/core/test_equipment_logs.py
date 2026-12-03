"""Tests for Equipment Certificate Logs PDF support."""
import os
import tempfile
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.contrib.auth.models import User
from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile

from docx import Document
import fitz

from core.cert_extract import extract_certificate, read_document
from core.models import EquipmentCertificateTemplate, EquipmentCertificateRecord


class EquipmentLogsPDFTests(TestCase):
    """PDF certificates extract the same fields as their .docx twin."""

    def setUp(self):
        self.files = tempfile.TemporaryDirectory()
        self.override = override_settings(EI_PRIVATE_STORAGE_ROOT=self.files.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(self.files.cleanup)

        self.user = User.objects.create_superuser(
            'pdfadmin', 'pdf@test.com', 'TestPassword123'
        )
        self.client.force_login(self.user)

        self.template = EquipmentCertificateTemplate.objects.create(
            name='Drilling Machine',
            activities=[
                'Equipment Owner', 'Equipment Description', 'Manufacturer',
                'Model Number', 'Serial/Tag Number', 'Range/Size',
                'Env. Conditions', 'Tested at', 'Test Date', 'Tested By',
            ],
            columns=[
                'Applied voltage (V)', 'Frequency (Hz)', 'Applied Current (A)',
                'Power (W)', 'Speed (RPM)',
            ],
            created_by=self.user,
            actor_name=self.user.username,
        )

    def _make_docx(self, path):
        """Create a .docx certificate with drilling-machine content."""
        doc = Document()
        doc.add_heading('CALIBRATION CERTIFICATE', 0)
        doc.add_paragraph('Certificate No: DM-004-2026')
        doc.add_paragraph('Serial/Tag Number: DM-004')
        doc.add_paragraph('Equipment Owner: Engineering Automation Technology Ltd')
        doc.add_paragraph('Equipment Description: Drilling Machine DM-3000')
        doc.add_paragraph('Manufacturer: Dewalt')
        doc.add_paragraph('Model Number: DWD024')
        doc.add_paragraph('Range/Size: 1/2" (13mm)')
        doc.add_paragraph('Env. Conditions: 31°C')
        doc.add_paragraph('Tested at: EATL Fab Yard, Eket')
        doc.add_paragraph('Test Date: 27th May, 2026')
        doc.add_paragraph('Tested By: George Elijah')
        table = doc.add_table(rows=2, cols=5)
        hdr = table.rows[0].cells
        for i, h in enumerate(
            ['Applied voltage (V)', 'Frequency (Hz)', 'Applied Current (A)',
             'Power (W)', 'Speed (RPM)']
        ):
            hdr[i].text = h
        row = table.rows[1].cells
        for i, v in enumerate(['220-240', '50/60', '5.5', '940', '9,890']):
            row[i].text = v
        doc.save(path)

    def _make_pdf_from_text(self, path, text):
        """Create a text-based PDF using fitz (PyMuPDF)."""
        pdf = fitz.open()
        page = pdf.new_page()
        y = 50
        for line in text.split('\n'):
            page.insert_text((50, y), line, fontsize=10)
            y += 15
        pdf.save(path)
        pdf.close()

    def _make_scanned_pdf(self, path):
        """Create a PDF with no extractable text (simulates a scanned image)."""
        pdf = fitz.open()
        page = pdf.new_page()
        page.draw_rect(fitz.Rect(50, 50, 400, 300), color=(0, 0, 0), width=1)
        pdf.save(path)
        pdf.close()

    def test_text_pdf_matches_docx_fields(self):
        """A text PDF extracts the same template fields as its .docx twin."""
        tmp = self.files.name
        docx_path = os.path.join(tmp, 'DM-004.docx')
        pdf_path = os.path.join(tmp, 'DM-004.pdf')

        self._make_docx(docx_path)

        # Read docx content to build an equivalent PDF
        doc = Document(docx_path)
        text_parts = []
        for p in doc.paragraphs:
            if p.text.strip():
                text_parts.append(p.text)
        for table in doc.tables:
            for row in table.rows:
                text_parts.append(' | '.join(c.text for c in row.cells))
        self._make_pdf_from_text(pdf_path, '\n'.join(text_parts))

        result_docx = extract_certificate(docx_path, 'DM-004.docx', self.template)
        result_pdf = extract_certificate(pdf_path, 'DM-004.pdf', self.template)

        # Both should be non-scanned and extract the same core fields
        self.assertEqual(result_docx['provider'], 'docx')
        self.assertEqual(result_pdf['provider'], 'pdf')
        self.assertGreater(result_pdf['text_length'], 0)

        # Core activity fields should match between docx and pdf
        for slug in ('equipment_owner', 'equipment_description', 'manufacturer',
                     'model_number', 'serial_tag_number', 'range_size',
                     'env_conditions', 'tested_at', 'test_date', 'tested_by'):
            self.assertEqual(
                result_docx['activities'].get(slug, ''),
                result_pdf['activities'].get(slug, ''),
                f'Field {slug} differs between docx and pdf',
            )

    def test_scanned_pdf_shows_no_text(self):
        """A scanned/empty PDF returns provider pdf-scanned-no-ocr with no text."""
        tmp = self.files.name
        pdf_path = os.path.join(tmp, 'scanned.pdf')
        self._make_scanned_pdf(pdf_path)

        text, tables, provider = read_document(pdf_path, 'scanned.pdf')
        self.assertEqual(provider, 'pdf-scanned-no-ocr')
        self.assertEqual(len(text.strip()), 0)
        self.assertEqual(tables, [])

        result = extract_certificate(pdf_path, 'scanned.pdf', self.template)
        self.assertEqual(result['provider'], 'pdf-scanned-no-ocr')
        self.assertEqual(result['text_length'], 0)
        # All extracted fields should be empty
        for value in result['fields'].values():
            self.assertEqual(value, '')

    def test_docx_still_works(self):
        """Existing .docx extraction still works unchanged."""
        tmp = self.files.name
        docx_path = os.path.join(tmp, 'DM-004.docx')
        self._make_docx(docx_path)

        result = extract_certificate(docx_path, 'DM-004.docx', self.template)
        self.assertEqual(result['provider'], 'docx')
        self.assertEqual(result['activities']['serial_tag_number'], 'DM-004')
        self.assertEqual(result['activities']['equipment_owner'],
                         'Engineering Automation Technology Ltd')
        self.assertEqual(result['activities']['manufacturer'], 'Dewalt')
        self.assertEqual(result['activities']['test_date'], '27th May, 2026')

    def test_upload_scanned_pdf_shows_error(self):
        """Uploading a scanned PDF shows the clear error message."""
        tmp = self.files.name
        pdf_path = os.path.join(tmp, 'scanned.pdf')
        self._make_scanned_pdf(pdf_path)

        with open(pdf_path, 'rb') as fh:
            uploaded = SimpleUploadedFile('scanned.pdf', fh.read(),
                                          content_type='application/pdf')

        response = self.client.post(
            reverse('equipment_log_upload'),
            {'template': self.template.pk, 'certificate': uploaded},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'core/equipment_logs/upload_step1.html')
        self.assertContains(
            response,
            'This PDF is a scan and has no readable text. Upload the Word version.',
        )
