"""Read-only Bird checks and private connection configuration."""

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import app
from bird_api import BirdClient, SENDER

STATE = app.STATE


def load_config():
    key = os.getenv('BIRD_API_KEY')
    if app.DEMO:
        raise FileNotFoundError('The offline demo does not connect to Bird.')
    problems = []
    if not key:
        problems.append('BIRD_API_KEY is not set.')
    if not SENDER:
        problems.append('BIRD_SENDER is not set.')
    elif not app.valid_e164(SENDER):
        problems.append('BIRD_SENDER must be in E.164 format: + and country code, no spaces.')
    if problems:
        raise FileNotFoundError(' '.join(problems))
    return {
        'api_key': key,
        'allow_read_only_connection': True,
        'enable_send': os.getenv('CAMPAIGN_SEND_ENABLED') == 'true',
    }


def status():
    path = STATE / 'connection-status.json'
    if not path.exists():
        return {'status': 'Not checked', 'sending_enabled': False}
    return json.loads(path.read_text())


def check():
    try:
        config = load_config()
    except FileNotFoundError as exc:
        return {'status': 'Not connected', 'reason': str(exc), 'sending_enabled': False}
    if config.get('allow_read_only_connection') is not True:
        raise ValueError('Only the approved read-only connection is available.')
    client = client_from_config()
    audiences = list(client.pages('/v1/audiences'))
    senders = list(client.pages('/v1/sms/senders'))
    suppressions = list(client.pages('/v1/sms/suppressions', {'originator': SENDER}))
    preferences = list(client.pages('/v1/preferences', {'channel': 'sms'}))
    result = {
        'status': 'Connected — read-only checks',
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'audiences': len(audiences), 'senders': len(senders),
        'active_sender_suppressions': len(suppressions),
        'recorded_sms_preferences': len(preferences),
        'sending_enabled': False,
        'live_eligibility': 'Not checked',
        'note': 'API access is verified. Campaign recipient eligibility, final price and dispatch have not been verified.',
    }
    STATE.mkdir(exist_ok=True, mode=0o700)
    path = STATE / 'connection-status.json'
    with tempfile.NamedTemporaryFile('w', dir=STATE, delete=False) as f:
        try:
            json.dump(result, f, indent=2)
            f.write('\n')
            f.close()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)
    return result


def client_from_config():
    config = load_config()
    if config.get('allow_read_only_connection') is not True:
        raise ValueError('Bird connection has not been authorized.')
    return BirdClient(config['api_key'], allow_network=True, enable_send=False)
