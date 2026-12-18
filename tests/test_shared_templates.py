import json
import re
import subprocess
from pathlib import Path
from html.parser import HTMLParser
from html import unescape

from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from jinja2 import Environment, FileSystemLoader, select_autoescape

import beedesk_notes


class SharedTemplateTests(SimpleTestCase):
    def fixture(self, action, form_fields, *, title, message='', reconcile=False, labels=None):
        return dict(
            action=action, title=title, correction=False, deleting=False,
            has_form=True, has_labels=bool(labels), message=message, reconcile=reconcile,
            base_template='notes/base.html', static_url='/static/notes/notes.css',
            note=None, initial={'title': 'Current <draft>', 'name': '', 'body': 'Current body'},
            folder={'name': 'Private'}, labels=labels or [],
            links={'back': '/folder/k1/', 'cancel': '/folder/k1/',
                   'compare': '/folder/k1/n1/', 'reload': '/folder/k1/n1/edit/',
                   'create_label': '/folder/k1/labels/new/'},
            fields={'intent': 'cmd-key', 'version': '2', 'basis': 'scope-key',
                    'work_binding': 'signed-binding'},
            hidden_fields=[{'name': key, 'value': value} for key, value in (
                ('intent', 'cmd-key'), ('version', '2'), ('basis', 'scope-key'),
                ('work_binding', 'signed-binding'))],
            form_fields=form_fields,
            reason_field=next((field for field in form_fields if field['name'] == 'reason'), None),
            csrf_token='csrf-token',
        )

    def render_both(self, context, template='notes/editor.html'):
        package_templates = Path(beedesk_notes.__file__).parent / 'templates'
        jinja = Environment(loader=FileSystemLoader(str(package_templates)),
                            autoescape=select_autoescape(['html', 'htm', 'xml']))
        expected = jinja.get_template(template).render(context)
        script = Path(__file__).with_name('nunjucks_render.js')
        actual = subprocess.run(
            ['node', str(script), str(package_templates), template], input=json.dumps(context),
            text=True, capture_output=True, check=True,
        ).stdout
        self.assertEqual(self.dom(actual), self.dom(expected))
        self.assertNotIn('<draft>', actual)
        return actual

    @staticmethod
    def dom(source):
        class Events(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.events = []
                self.textarea_name = None
                self.textarea_content = ''

            def handle_starttag(self, tag, attrs):
                self.events.append(('start', tag, tuple(sorted(attrs))))
                if tag == 'textarea':
                    self.textarea_name = dict(attrs).get('name')
                    self.textarea_content = ''

            def handle_startendtag(self, tag, attrs):
                self.events.append(('empty', tag, tuple(sorted(attrs))))

            def handle_endtag(self, tag):
                if tag == 'textarea':
                    value = self.textarea_content.replace('\r\n', '\n').replace('\r', '\n')
                    if value.startswith('\n'):
                        value = value[1:]
                    self.events.append(('textarea_value', self.textarea_name, value))
                    self.textarea_name = None
                self.events.append(('end', tag))

            def handle_data(self, data):
                if self.textarea_name is not None:
                    self.textarea_content += data
                    return
                value = re.sub(r'\s+', ' ', data).strip()
                if value:
                    self.events.append(('text', value))

        parser = Events()
        parser.feed(source)
        parser.close()
        return parser.events

    @staticmethod
    def textarea_values(source):
        class Textareas(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.current = None
                self.values = {}

            def handle_starttag(self, tag, attrs):
                if tag == 'textarea':
                    self.current = dict(attrs).get('name')
                    self.values[self.current] = ''

            def handle_data(self, data):
                if self.current is not None:
                    self.values[self.current] += data

            def handle_endtag(self, tag):
                if tag == 'textarea':
                    self.current = None

        parser = Textareas()
        parser.feed(source)
        parser.close()
        values = {}
        for name, value in parser.values.items():
            value = value.replace('\r\n', '\n').replace('\r', '\n')
            values[name] = value[1:] if value.startswith('\n') else value
        return values

    def test_edit_form_fixture_is_identical_in_jinja_and_nunjucks(self):
        context = self.fixture('edit_note', [
            dict(name='title', id='id_title', label='Title', kind='textarea', input_type='text',
                 value='Draft <title> & "quote"', required=True, readonly=False, disabled=False,
                 has_errors=False, rows=2, choices=[], errors=[]),
            dict(name='body', id='id_body', label='Text', kind='textarea', input_type='text',
                 value='First line\nSecond <line>', required=False, readonly=False, disabled=False,
                 has_errors=False, rows=10, choices=[], errors=[]),
            dict(name='reason', id='id_reason', label='Reason for change (optional)', kind='input',
                 input_type='text', value='Keep <this> & that', required=False,
                 readonly=False, disabled=False, has_errors=False, rows=2, choices=[], errors=[]),
        ], title='Edit note', message='A correctable <error> & detail')
        rendered = self.render_both(context)
        self.assertIn('name="work_binding" value="signed-binding"', rendered)
        self.assertIn('Draft <title> & "quote"', unescape(rendered))
        self.assertIn('Keep &lt;this&gt; &amp; that', rendered)
        self.assertIn('A correctable &lt;error&gt; &amp; detail', rendered)
        self.assertIn('<form method="post"', rendered)

    def test_textarea_dom_values_preserve_line_breaks_in_both_engines(self):
        cases = (('title', 'edit_note'), ('body', 'edit_note'),
                 ('body', 'edit_section'), ('name', 'create_label'))
        values = ('\nStart', '\rStart', '\r\nStart', '\n\nStart', 'Start',
                  'Start\nEnd', '\n\r\r\nStart')
        for field_name, action in cases:
            for value in values:
                for conflict in (False, True):
                    with self.subTest(field=field_name, value=repr(value), conflict=conflict):
                        field = dict(name=field_name, id='id_' + field_name, label=field_name,
                                     kind='textarea', input_type='text', value=value, required=False,
                                     readonly=conflict, disabled=False, has_errors=True, rows=2,
                                     errors=['Bound <draft> error'])
                        context = self.fixture(action, [field], title='Edit',
                                               message='Conflict' if conflict else 'Invalid',
                                               reconcile=conflict)
                        rendered = self.render_both(context)
                        actual = self.textarea_values(rendered)[field_name]
                        expected = value.replace('\r\n', '\n').replace('\r', '\n')
                        self.assertEqual(actual, expected)
                        self.assertIn('Bound &lt;draft&gt; error', rendered)

    def test_membership_fixture_preserves_choices_and_stale_draft_mode(self):
        context = self.fixture('membership', [
            dict(name='label_ids', id='id_label_ids', label='Labels', kind='checkboxes',
                 input_type='checkbox', value=['k1'], required=False, readonly=False,
                 disabled=False, has_errors=False, rows=2, errors=[], choices=[
                     dict(value='k1', label='Open <tasks>', id='id_label_ids_0',
                          selected=True, disabled=False),
                     dict(value='k2', label='Archive & review', id='id_label_ids_1',
                          selected=False, disabled=False),
                 ]),
            dict(name='reason', id='id_reason', label='Reason for change (optional)', kind='input',
                 input_type='text', value='Draft reason', required=False, readonly=True,
                 disabled=False, has_errors=False, rows=2, choices=[], errors=[]),
        ], title='Choose labels', message='Choices changed', reconcile=True,
            labels=[{'id': 'k2', 'name': 'Archive & review'}])
        rendered = self.render_both(context)
        self.assertIn('checked', rendered)
        self.assertIn('readonly', rendered)
        self.assertNotIn('<form', rendered)
        self.assertIn('Open &lt;tasks&gt;', rendered)

    def test_document_fixture_and_optional_action_slots_render_in_both_engines(self):
        context = dict(
            base_template='notes/base.html', static_url='/static/notes/notes.css',
            title='', note={'id': 'n-public', 'title': 'Plan <one>', 'body': 'First & final',
                           'version': 3, 'labels': [{'name': 'Open & review'}]},
            section='notes', editable=True, links={'index': '/folder/f-public/'},
            note_links={'edit': '/folder/f-public/n-public/edit/',
                        'membership': '/folder/f-public/n-public/labels/',
                        'add_section': '/folder/f-public/n-public/sections/new/',
                        'delete': '/folder/f-public/n-public/delete/'},
            section_rows=[{'part': {'id': 's-public', 'body': 'Decision <two>'},
                           'edit': '/folder/f-public/n-public/sections/s-public/edit/',
                           'delete': '/folder/f-public/n-public/sections/s-public/delete/'}],
            request={}, user={'username': 'owner'}, folder={'name': 'Private'},
        )
        rendered = self.render_both(context, 'notes/documents.html')
        self.assertIn('Plan &lt;one&gt;', rendered)
        self.assertIn('First &amp; final', rendered)
        self.assertIn('Section 1', rendered)
        self.assertIn('s-public/edit/', rendered)

    def test_list_context_uses_plain_rows_and_pagination_values(self):
        context = dict(
            base_template='notes/base.html', static_url='/static/notes/notes.css',
            title='', note=None, section='notes', editable=True,
            links={'index': '/folder/f-public/', 'labels': '/folder/f-public/labels/',
                   'create_note': '/folder/f-public/new/'},
            query='A & B', has_notes=True, note_count_label='1 note',
            note_rows=[{'item': {'id': 'n-public', 'title': 'Plan <one>', 'version': 4},
                        'url': '/folder/f-public/n-public/', 'preview': 'Line & detail'}],
            has_pages=True, page_number=2, page_count=3,
            previous_url='/folder/f-public/?q=A%20%26%20B&page=1',
            next_url='/folder/f-public/?q=A%20%26%20B&page=3',
        )
        rendered = self.render_both(context, 'notes/documents.html')
        self.assertIn('Plan &lt;one&gt;', rendered)
        self.assertIn('Line &amp; detail', rendered)
        self.assertIn('Page 2 of 3', rendered)


class StandaloneTemplateTests(TestCase):
    def test_django_owned_login_shell_keeps_static_assets(self):
        response = Client().get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/static/notes/notes.css"')

