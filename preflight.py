"""Read selected live Bird audiences and prepare a private recipient snapshot."""

import csv
import hashlib
import json
import os
import secrets
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app import AUDIENCES, DEMO, IMPORTS, STATE, source_numbers
from connection import client_from_config


def save_private(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    temp = path.with_suffix('.tmp-' + secrets.token_hex(4))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(data, f, indent=2)
        f.write('\n')
    os.replace(temp, path)


def us_destination(phone):
    import phonenumbers

    try:
        parsed = phonenumbers.parse(phone, None)
    except phonenumbers.NumberParseException:
        return 'invalid'
    if not phonenumbers.is_valid_number(parsed):
        return 'invalid'
    if phonenumbers.region_code_for_number(parsed) != 'US':
        return 'outside_us'
    # Fixed US numbers may be SMS-capable or hosted, but we have no line-type
    # verification. Hold known fixed-only/toll-free/service destinations.
    if phonenumbers.number_type(parsed) not in (phonenumbers.PhoneNumberType.MOBILE, phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE):
        return 'non_mobile_numbering_type'
    return 'us_numbering_plan'


def source_categories():
    with (IMPORTS / 'source-audit.csv').open(newline='', encoding='utf-8-sig') as f:
        return {row['phone_number']: row['category'] for row in csv.DictReader(f)}


def run(keys, client=None, progress=None):
    if not isinstance(keys, list) or not keys or any(k not in AUDIENCES for k in keys):
        raise ValueError('Choose a known audience.')
    keys = sorted(set(keys))
    if not DEMO:
        client = client or client_from_config()
        categories = source_categories()
        if any(not AUDIENCES[key]['bird_id'] for key in keys):
            raise ValueError('Configure the selected Bird audience IDs before running preflight.')
    else:
        categories = {phone: 'subscribed_candidate' for phone in source_numbers('candidates')}
    records, groups = {}, []
    for key in keys:
        count = 0
        members = (
            ({'contact': {'phone_number': phone}} for phone in source_numbers(key))
            if DEMO else client.audience_contacts(AUDIENCES[key]['bird_id'])
        )
        for member in members:
            contact = member.get('contact', {})
            phone = contact.get('phone_number')
            count += 1
            if phone:
                records.setdefault(phone, {'phone': phone, 'contact_id': contact.get('id'), 'groups': []})['groups'].append(key)
            if progress and count % 100 == 0:
                progress({'stage': 'Reading ' + AUDIENCES[key]['name'], 'processed': sum(g['members'] for g in groups) + count})
        groups.append({'key': key, 'name': AUDIENCES[key]['name'], 'members': count})
    blocked = set() if DEMO else client.blocked_numbers()
    counts = Counter()
    recipients = []
    for phone, record in sorted(records.items()):
        if phone in blocked:
            counts['active_opt_out'] += 1
            continue
        classification = "us_numbering_plan" if DEMO else us_destination(phone)
        if classification != 'us_numbering_plan':
            counts[classification] += 1
            continue
        review = categories.get(phone) != 'subscribed_candidate'
        record.update({'requires_consent_review': review, 'source_category': categories.get(phone, 'not_in_original_import')})
        recipients.append(record)
        counts['us_not_blocked'] += 1
        if review:
            counts['consent_review_required'] += 1
        else:
            counts['source_positive_candidate'] += 1
    snapshot_id = 'snap_' + secrets.token_hex(10)
    digest = hashlib.sha256(json.dumps({'keys':keys, 'recipients':recipients},sort_keys=True).encode()).hexdigest()
    result = {
        'id':snapshot_id, 'created_at':datetime.now(timezone.utc).isoformat(), 'audiences':keys,
        'groups':groups, 'source_members':sum(g['members'] for g in groups),
        'unique_phones':len(records), 'counts':dict(counts), 'digest':digest,
        'recipients':recipients,
        'consent_basis':'Synthetic fixture data. Sending is disabled.' if DEMO else 'Review and confirm the latest consent records before approval.',
        'note':'U.S. numbering-plan validation is not carrier lookup, proof of mobile ownership, deliverability, or proof of consent. Review flags must be acknowledged before approving a campaign.'
    }
    save_private(STATE / 'snapshots' / (snapshot_id + '.json'), result)
    save_private(STATE / 'last-preflight.json', public(result))
    return result


def load(snapshot_id):
    if not isinstance(snapshot_id,str) or not snapshot_id.startswith('snap_') or not snapshot_id.replace('_','').isalnum():
        raise ValueError('Invalid snapshot.')
    return json.loads((STATE / 'snapshots' / (snapshot_id + '.json')).read_text())


def public(snapshot):
    return {k:v for k,v in snapshot.items() if k != 'recipients'}
