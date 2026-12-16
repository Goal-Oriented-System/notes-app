"""Append-only boundaries for shared evidence and the app's saved receipt."""

from contextvars import copy_context
from unittest.mock import patch
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.db import transaction
from django.test import TransactionTestCase, override_settings

from apps.notes.models import Note, Revision, _service_writes
from apps.notes.services import _receipt
from work_history.models import Change, Operation
from work_history.operations import tracked_write
from work_history.tracking import record_changes

from .fixtures import HistoryFixture


@override_settings(SECURE_SSL_REDIRECT=False)
class EvidenceTests(HistoryFixture, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.original = Operation.objects.get(action='notes.create_note')
        revision = self.original.revision
        self.event = (self.original, Note, revision.before, revision.after)
        self.rows = (self.original, self.original.changes.get(), revision)

    def snapshot(self):
        return [list(model.objects.order_by('pk').values()) for model in (Operation, Change, Revision)]

    def mutations(self, row):
        model = type(row)
        values = {f.attname: getattr(row, f.attname) for f in model._meta.fields if not f.primary_key}
        if model is Operation:
            values['key_digest'] = 'a' * 64
        fresh = model(**values)
        field = {Operation: 'reason', Change: 'kind', Revision: 'after'}[model]
        for obj in (row, fresh):
            for options in ({}, {'force_insert': True}, {'force_update': True}, {'update_fields': [field]}):
                yield f'save adding={obj._state.adding} {options}', lambda: obj.save(**options)
            yield 'save_base', lambda: obj.save_base(raw=True)
            yield 'delete', obj.delete
        for manager in (model.objects, model._base_manager, model._default_manager):
            yield 'create', lambda: manager.create(**values)
            for pk in (row.pk, uuid4() if model is Revision else 999999):
                yield 'get_or_create', lambda: manager.get_or_create(pk=pk, defaults=values)
                yield 'update_or_create', lambda: manager.update_or_create(pk=pk, defaults=values)
            yield 'bulk_create', lambda: manager.bulk_create([fresh])
            yield 'ignore conflicts', lambda: manager.bulk_create([row], ignore_conflicts=True)
            yield 'upsert', lambda: manager.bulk_create(
                [row], update_conflicts=True, update_fields=[field], unique_fields=['pk'],
            )
            qs = manager.using('default').filter(pk=row.pk)
            yield 'delete queryset', qs.delete
            for name in values:
                yield 'save ' + name, lambda: row.save(update_fields=[name])
                yield 'update ' + name, lambda: qs.update(**{name: values[name]})
                yield 'bulk_update ' + name, lambda: qs.bulk_update([row], [name])

    def assert_blocked(self):
        for row in self.rows:
            for kind, attempt in self.mutations(row):
                with self.subTest(model=row._meta.label, path=kind), self.assertRaisesRegex(RuntimeError, 'append-only'):
                    attempt()

    def test_model_manager_queryset_bulk_and_upsert(self):
        before = self.snapshot()
        self.original.reason = 'tampered'
        self.rows[1].kind = 'delete'
        self.rows[2].after = {'forged': True}
        self.assert_blocked()
        with _service_writes():
            self.assert_blocked()
        self.assertEqual(self.snapshot(), before)

    def test_reverse_managers_fail_closed(self):
        before = self.snapshot()
        operation, change, _ = self.rows
        other = Operation.objects.exclude(pk=operation.pk).first()
        for related, row in (
            (self.owner.operation_set, operation), (self.session.operation_set, operation),
            (self.project.operation_set, operation), (self.project.change_set, change),
            (other.changes, change),
        ):
            for bulk in (True, False):
                for verb, arg in (('add', row), ('set', [row])):
                    with self.subTest(field=related.field.name, verb=verb, bulk=bulk):
                        with self.assertRaisesRegex(RuntimeError, 'append-only'), transaction.atomic():
                            getattr(related, verb)(arg, bulk=bulk)
                        row.refresh_from_db()
            with self.assertRaisesRegex(RuntimeError, 'append-only'):
                related.create()
        self.assertEqual(self.snapshot(), before)

    def test_async_writes_share_the_guard(self):
        async def attempts():
            for row in self.rows:
                qs = type(row).objects.filter(pk=row.pk)
                for method, args in (
                    (row.asave, ()), (row.adelete, ()), (qs.aupdate, ()), (qs.adelete, ()),
                    (qs.acreate, ()), (qs.abulk_create, ([row],)), (qs.abulk_update, ([row], ['id'])),
                    (qs.aget_or_create, ()), (qs.aupdate_or_create, ()),
                ):
                    with self.subTest(model=row._meta.label, method=method.__name__):
                        with self.assertRaisesRegex(RuntimeError, 'append-only'):
                            await method(*args)

        before = self.snapshot()
        async_to_sync(attempts)()
        self.assertEqual(self.snapshot(), before)

    def test_completed_operation_cannot_be_reused_even_inside_another_write(self):
        before = self.snapshot()
        for scope in (transaction.atomic, _service_writes):
            with scope(), self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                record_changes(*self.event)
        with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
            record_changes(*self.event)
        self.assertEqual(self.snapshot(), before)

        def check(current, root, old, new):
            self.assert_blocked()
            # Both a completed operation and a different instance of the
            # in-flight row must be rejected before the legitimate batch.
            for wrong in (self.original, Operation.objects.get(pk=current.pk)):
                with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                    record_changes(wrong, root, old, new)
            original_pk = current.pk
            current.pk = self.original.pk
            with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                record_changes(current, root, old, new)
            current.pk = original_pk
            record_changes(current, root, old, new)
            with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                record_changes(current, root, old, new)

        with patch('apps.notes.services.record_changes', side_effect=check):
            self.write('create_note', {'title': 'Second'})
        for prior, current in zip(before, self.snapshot()):
            self.assertEqual(len(current), len(prior) + 1)
            for row in prior:
                self.assertIn(row, current)

    def test_replay_never_opens_an_append_window(self):
        for idx, title in enumerate(('First', 'Changed')):
            # No-op receipts must also be sealed even though they have zero changes.
            data = {'version': 2, 'title': title}
            key = f'key-{idx}'
            result = self.submit('edit_note', data, key, note_id=self.nid)
            before = self.snapshot()

            def replay(revision):
                with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                    record_changes(revision.operation, Note, revision.before, revision.after)
                return _receipt(revision)

            with patch('apps.notes.services._receipt', side_effect=replay):
                self.assertEqual(self.submit('edit_note', data, key, note_id=self.nid), result)
            self.assertEqual(self.lookup('edit_note', key).json(), result)
            self.assertEqual(self.snapshot(), before)

    def test_missing_batch_aborts_reservation(self):
        before = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, 'Missing evidence'):
            with tracked_write(self.actor, self.pid, self.sid, action='notes.create_note',
                               key='unused', reason='', command={}, revision_model=Revision):
                pass
        self.assertEqual(self.snapshot(), before)

    def test_rollback_invalidates_pending_and_consumed_batches(self):
        before = self.snapshot()
        for consume in (False, True):
            captured = []

            def fail(*event):
                captured.append((copy_context(), event))
                if consume:
                    record_changes(*event)
                raise RuntimeError('abort')

            with patch('apps.notes.services.record_changes', side_effect=fail), self.assertRaisesRegex(RuntimeError, 'abort'):
                self.submit('create_note', {'title': 'Pending'}, 'retry')
            context, event = captured[0]
            with transaction.atomic():
                with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                    record_changes(*event)
                with self.assertRaisesRegex(RuntimeError, 'fresh operation'):
                    context.run(record_changes, *event)
            self.assert_blocked()
            self.assertEqual(self.snapshot(), before)
        self.submit('create_note', {'title': 'Pending'}, 'retry')
        self.assertEqual(Note.objects.filter(title='Pending').count(), 1)
        self.assert_clock(2, [(2, 'open')])

    def test_copied_mutation_context_expires_on_commit_and_rollback(self):
        for fail in (False, True):
            captured = []
            save = Note.save

            def capture(note, **kwargs):
                captured.append(copy_context())
                save(note, **kwargs)
                if fail:
                    raise RuntimeError('abort')

            with patch.object(Note, 'save', capture):
                if fail:
                    with self.assertRaisesRegex(RuntimeError, 'abort'):
                        self.write('create_note', {'title': 'Lost'})
                else:
                    self.write('create_note', {'title': 'Kept'})
            context, = captured
            with self.subTest(fail=fail), self.assertRaisesRegex(RuntimeError, 'services.apply'):
                context.run(Note.objects.filter(pk=self.nid).update, title='Untracked')
            self.assertEqual(Note.objects.get(pk=self.nid).title, 'First')
