from copy import deepcopy
from uuid import UUID

from django.test import SimpleTestCase, TestCase
from django.urls import resolve, reverse

from notes.keys import ScopeKey, LabelKey, NoteKey, SectionKey, _codec
from standalone.models import Label, NoteSection, StandaloneIdentity
from notes.services import COMMANDS, apply, browse, read
from notes.transport import decode_command, public_receipt, public_record
from .test_documents import Documents, User


class PublicKeys(SimpleTestCase):
    def test_fixed_vectors_and_word_boundaries(self):
        folder = ScopeKey()
        for pk, key in [(1, 'f-mxtbtl'), (7, 'f-znytrk'),
                        (2476098, 'f-hhhhhh'), (2476099, 'f-pksssss'),
                        (2**63 - 1, 'f-zlbvxrqwzchhppkk')]:
            self.assertEqual(folder.to_url(pk), key)
            self.assertEqual(folder.to_python(key), pk)
        for bad in (0, -1, 2**63, True, '7', None, 1.0):
            with self.assertRaises(ValueError):
                folder.to_url(bad)
        vectors = {0: 'bwlcgb', 1: 'txrbqg', 2**41: 'txrtqd', 2**82: 'tjrbqd',
                   2**128 - 1: 'rspvlhdhswdmxsxmpztcvvqjqbjknhgmmd'}
        for prefix, converter in [('n-', NoteKey()), ('s-', SectionKey()), ('l-', LabelKey())]:
            for number, body in vectors.items():
                self.assertEqual(converter.to_url(str(UUID(int=number))), prefix + body)
            for bit in range(128):
                for delta in (-1, 0, 1):
                    pk = UUID(int=2**bit + delta)
                    self.assertEqual(converter.to_python(converter.to_url(pk)), pk)
            for bad in (None, 7, True, '', 'n-vxmDzq'):
                with self.assertRaises(ValueError):
                    converter.to_url(bad)

    def test_reject_aliases_wrong_types_arity_range_and_alphabet(self):
        cases = [(ScopeKey(), 'f-znytrk', [[0], [1, 2], [1, 2, 3]])]
        for converter in (NoteKey(), SectionKey(), LabelKey()):
            cases.append((converter, converter.to_url(UUID(int=1)),
                          [[1], [1, 2], [1, 2, 3, 4], [2**46, 0, 0], [0, 2**41, 0], [0, 0, 2**41]]))
        for converter, key, invalid in cases:
            bad_keys = [other for _, other, _ in cases if key != other]
            bad_keys.extend(key[:2] + _codec.encode(words) for words in invalid)
            bad_keys.extend([None, False, 1, [], {}, '', str(UUID(int=1)), '7',
                             key.upper(), key + '\n', key + '/', key + 'é',
                             key[:2] + 'vxmDzq', key[:2] + 'a' * 26, key[:5]])
            for value in bad_keys:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    converter.to_python(value)

        with self.assertRaises(ValueError):
            ScopeKey().to_python('f-' + 'b' * 17)

    def test_only_decode_typed_input_fields(self):
        body = dict(note_id='n-txrbqg', section_id='s-txrbqg', label_id='l-txrbqg',
                    label_ids=['l-txrbqg'], title='n-txrbqg', version=1)
        before = deepcopy(body)
        pk = UUID(int=1)
        self.assertEqual(decode_command(body), dict(body, note_id=pk, section_id=pk,
                                                    label_id=pk, label_ids=[pk]))
        self.assertEqual(body, before)
        for value in (None, [], 'bad', dict(note_id=pk), dict(section_id='n-txrbqg'),
                      dict(label_id=str(pk)), dict(label_ids='l-txrbqg'), dict(label_ids=None),
                      dict(label_ids=['l-txrbqg', 'n-txrbqg']), dict(label_ids=['l-txrbqg1'])):
            with self.subTest(value=value), self.assertRaises(ValueError):
                decode_command(value)


class StandaloneKeys(Documents, TestCase):
    def test_typed_paths_scope_and_membership(self):
        note = self.create()
        self.save('add_section', note.pk, body='Topic')
        sid = NoteSection.objects.get().pk
        self.save('create_label', name='New')
        lid = Label.objects.get().pk
        url, data = self.form('membership', note.pk)
        label = LabelKey().to_url(lid)
        self.assertContains(self.client.get(url), f'value="{label}"')
        for bad in (str(lid), NoteKey().to_url(lid), 'l-vxmDzq1'):
            self.assertEqual(self.client.post(url, dict(data, label_ids=[bad])).status_code, 400)
        self.assertFalse(note.labels.exists())
        self.receipts(3)
        self.assertEqual(self.client.post(url, dict(data, label_ids=[label])).status_code, 302)
        paths = []
        folder = self.pid
        other = self.another()
        for action, field, converter, ids in [
            ('detail', 'note_id', NoteKey(), [note.pk]),
            ('edit_section', 'section_id', SectionKey(), [note.pk, sid]),
            ('rename_label', 'label_id', LabelKey(), [lid]),
        ]:
            name = 'documents:' + action
            path = reverse(name, args=[folder, *ids])
            paths.append(path)
            match = resolve(path)
            self.assertEqual(match.kwargs['scope_id'], folder)
            self.assertEqual(match.kwargs[field], ids[-1])
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            for pk in (note.pk, sid, lid):
                self.assertNotContains(response, str(pk))
            self.assertEqual(self.client.get(reverse(name, args=[other.pk, *ids])).status_code, 404)
            target = converter.to_url(ids[-1])
            self.assertIn('/' + target + '/', path)
            for wrong in (str(ids[-1]), 'f-AXs1ig', target[:2] + 'vxmDzq1'):
                self.assertEqual(self.client.get(path.replace(target, wrong)).status_code, 404)
        for bad in ('1', 'f-UkLWZga', 'n-vxmDzq'):
            self.assertEqual(self.client.get(f'/folders/{bad}/').status_code, 404)
        self.client.force_login(User.objects.create_superuser('outsider'))
        for path in paths:
            self.assertEqual(self.client.get(path).status_code, 403)

    def test_receipt_projection_survives_deletion_without_lookup_or_evidence_changes(self):
        saved = []

        def execute(action, payload):
            fields = decode_command(payload)
            targets = {key: fields.pop(key) for key in COMMANDS[action][0]}
            return apply(self.user, self.pid, action, fields, key=action, **targets)

        def write(action, **payload):
            receipt = execute(action, payload)
            original = deepcopy(receipt)
            with self.assertNumQueries(0):
                wire = public_receipt(receipt)
            self.assertEqual(receipt, original)
            self.assertEqual(wire['operation_id'], receipt['operation_id'])
            self.assertEqual(wire['version'], receipt['version'])
            if wire['result']:
                self.assertEqual(wire['root_id'], wire['result']['id'])
            saved.append((action, payload, wire))
            return wire['root_id']

        label = write('create_label', name='Tag')
        note = write('create_note', title='First', label_ids=[label])
        write('add_section', note_id=note, version=1, body='Text')
        detail = saved[-1][2]['result']
        sid = detail['sections'][0]['id']
        self.assertEqual(detail['labels'][0]['id'], label)
        internal = NoteKey().to_python(note)
        self.assertEqual(public_record('notes', read(self.user, self.pid, 'notes', internal)), detail)
        self.assertEqual(public_record('notes', browse(self.user, self.pid, '', 1)[0])['id'], note)
        self.assertEqual(public_record('labels', read(self.user, self.pid, 'labels')[0])['id'], label)
        write('edit_section', note_id=note, section_id=sid, version=2, body='Edited')
        self.assertEqual(write('delete_note', note_id=note, version=3), note)
        self.assertEqual(write('delete_label', label_id=label, version=1), label)
        reserved = set(StandaloneIdentity.objects.filter(
            model_label__in=('notes.note', 'notes.notesection', 'notes.label')
        ).values_list('object_id', flat=True))
        self.assertEqual(reserved, {str(internal), str(SectionKey().to_python(sid)),
                                    str(LabelKey().to_python(label))})
        for action, payload, expected in saved:
            with self.subTest(action=action):
                replay = execute(action, payload)
                self.assertEqual(public_receipt(replay), expected)
                with self.assertNumQueries(0):
                    self.assertEqual(public_receipt(replay), expected)
        self.receipts(len(saved))
