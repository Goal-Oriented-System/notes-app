"""Project trusted Notes results into public values without changing evidence."""

from .keys import LabelKey, NoteKey, SectionKey


def decode_command(data):
    """Decode only body identifiers. URL targets already came through converters."""
    if not isinstance(data, dict):
        raise ValueError('Expected a command object')
    result = data.copy()
    for name, converter in (('note_id', NoteKey()), ('section_id', SectionKey()), ('label_id', LabelKey())):
        if name in data:
            result[name] = converter.to_python(data[name])
    if 'label_ids' in data:
        if not isinstance(data['label_ids'], list):
            raise ValueError('Expected a label list')
        result['label_ids'] = [LabelKey().to_python(key) for key in data['label_ids']]
    return result


def public_record(resource, row):
    """Encode a browse row, live detail or saved snapshot, including children."""
    converter = {'notes': NoteKey(), 'labels': LabelKey(), 'sections': SectionKey()}[resource]
    result = dict(row, id=converter.to_url(row['id']))
    for children in ('labels', 'sections'):
        if children in row:
            result[children] = [public_record(children, item) for item in row[children]]
    return result


def public_receipt(receipt):
    """The same projection applies to fresh writes, exact retries and recovery."""
    label = receipt['action'].endswith('_label')
    converter = LabelKey() if label else NoteKey()
    result = receipt['result']
    if result is not None:
        result = public_record('labels' if label else 'notes', result)
    return dict(receipt, root_id=converter.to_url(receipt['root_id']), result=result)
