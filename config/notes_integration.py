"""Standalone idempotency and identity protection for reusable Notes commands."""

import hashlib
import json
from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.db import transaction

from beedesk_notes.integration import IntegrationError
from beedesk_notes.model_resolution import get_command_model, get_identity_model
from config.models import _JOURNAL_RESERVATION_KEY, _finalize_command_once


class _Receipt:
    def __init__(self, row):
        self.pk = row.legacy_operation_id or row.pk
        self.action = row.action
        self.before = row.before
        self.after = row.after
        self.row = row


class StandaloneIntegration:
    """Small host boundary: admission, replay receipt and identity tombstones."""

    def identity_exists(self, model, object_id):
        Identity = get_identity_model()
        return Identity.objects.filter(model_label=model._meta.label_lower,
                                       object_id=str(object_id)).exists()

    def protect_identity(self, model, object_id):
        Identity = get_identity_model()
        Identity.objects._reserve(_JOURNAL_RESERVATION_KEY, model_label=model._meta.label_lower,
                                  object_id=str(object_id))

    @contextmanager
    def admit(self, actor, folder_id, context, *, action, key, reason, command, root):
        if context is not None:
            raise PermissionDenied
        encoded = json.dumps([root._meta.label_lower, reason, command], sort_keys=True,
                             separators=(',', ':'), allow_nan=False)
        fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
        legacy = json.dumps([[root._meta.label_lower, 'notes.revision'], reason, command],
                            sort_keys=True, separators=(',', ':'), allow_nan=False)
        legacy_fingerprint = hashlib.sha256(legacy.encode()).hexdigest()
        key_digest = hashlib.sha256(key.encode()).hexdigest()
        Command = get_command_model()
        with transaction.atomic():
            if not actor.is_authenticated or not actor.is_active:
                raise PermissionDenied
            row, created = Command.objects._reserve(
                _JOURNAL_RESERVATION_KEY,
                folder_id=folder_id, actor_id=actor.pk, action=action, key_digest=key_digest,
                defaults=dict(fingerprint=fingerprint, action=action, reason=reason,
                              root_model=root._meta.label_lower),
            )
            if row.fingerprint not in {fingerprint, legacy_fingerprint} or row.action != action:
                raise IntegrationError('idempotency_conflict', 409)
            if not self._authorized(actor, folder_id):
                raise PermissionDenied
            receipt = _Receipt(row)
            yield receipt, created
            if not self._authorized(actor, folder_id):
                raise PermissionDenied

    @staticmethod
    def _authorized(actor, folder_id):
        from beedesk_notes.model_resolution import get_folder_model
        Folder = get_folder_model()
        return Folder.objects.filter(pk=folder_id, owner_id=actor.pk, owner__is_active=True).exists()

    @staticmethod
    def record(receipt, root, before, after):
        row = receipt.row
        row.before, row.after = before, after
        snapshot = after or before
        if snapshot:
            row.root_model = root._meta.label_lower
            row.root_id = snapshot['id']
        with _finalize_command_once():
            row.save(update_fields=['before', 'after', 'root_model', 'root_id'])
        receipt.before, receipt.after = before, after
