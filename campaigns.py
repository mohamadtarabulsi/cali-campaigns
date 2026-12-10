"""Durable campaign queue. Only individually approved campaigns may dispatch."""

import fcntl
import hashlib
import json
import logging
import math
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import islice
from pathlib import Path
from zoneinfo import ZoneInfo

from requests import ConnectionError, Timeout

from app import DEMO, STATE, has_stop_instruction, identifies_brand, segment_info
from bird_api import BirdClient, BirdError, DispatchLedger, NeedsReconciliation, Release, SENDER
from connection import client_from_config, load_config
from preflight import load, public

CENTRAL = ZoneInfo('America/Chicago')
TERMINAL = {'delivered','failed','undelivered','expired','rejected','canceled'}
ACTIVE = {'scheduled','running','waiting_delivery'}
FAILURE_REVIEW_NOTICE = 'Delivery failures exceed 5%. Review results before continuing.'
FASTER_BATCH_GAP_SECONDS = 2  # Bird pay-as-you-go allows 30 batches per minute.
SANDBOX = {'+15005550006','+15005550002','+15005550009'}
LOCK = threading.RLock()
LOGGER = logging.getLogger(__name__)


def now_utc():
    return datetime.now(timezone.utc)


def iso(value):
    return value.astimezone(timezone.utc).isoformat()


def sending_open(campaign, at):
    if campaign.get('sandbox_test'):
        return True
    local=at.astimezone(CENTRAL)
    options=campaign['options']
    until=options.get('extra_send_until')
    if until and datetime.fromisoformat(options['start_at']) <= at < datetime.fromisoformat(until):
        return True
    return 14 <= local.hour < 17 and not (local.weekday()==6 and until)


def money(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result <= 0:
            raise ValueError()
        return result
    except (InvalidOperation, ValueError):
        raise ValueError('Use a positive dollar amount.') from None


def settings(data, at=None):
    at = at or now_utc()
    start = str(data.get('start_central', '')).strip()
    start_at = datetime.fromisoformat(start).replace(tzinfo=CENTRAL).astimezone(timezone.utc) if start else at
    stop_at = start_at + timedelta(days=7)
    try:
        limit, pilot = int(data.get('recipient_limit', 100)), int(data.get('pilot_limit', 25))
    except (ValueError,TypeError):
        raise ValueError('Enter a whole number for maximum recipients and pilot size.') from None
    if not 1 <= limit <= 50000 or not 1 <= pilot <= 100:
        raise ValueError('Use a recipient limit of 1–50,000 and a pilot of 1–100.')
    budget, allowance = money(data.get('budget_usd', '')), money(data.get('segment_allowance_usd', '0.01'))
    if allowance > 1:
        raise ValueError('Review the per-segment cost allowance.')
    return {'start_at':iso(start_at),'stop_at':iso(stop_at),'recipient_limit':limit,'pilot_limit':min(pilot,limit),'budget_usd':str(budget),'segment_allowance_usd':str(allowance),'batch_size':100,'batch_gap_seconds':45,'sending_window_central':'14:00–17:00','pilot_passed':False}


def live_enabled():
    if DEMO:
        return False
    try:
        config = load_config()
        return config.get('enable_send') is True
    except (OSError,ValueError):
        return False


class Store:
    def __init__(self, path=None):
        self.path = Path(path or STATE / 'campaigns.sqlite3')
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.path.parent.chmod(0o700)
        with self.connect() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS campaigns(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS messages(campaign TEXT NOT NULL, phone TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', message_id TEXT, result TEXT, PRIMARY KEY(campaign,phone));
            ''')
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        conn=sqlite3.connect(self.path,timeout=30)
        conn.row_factory=sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get(self,campaign_id):
        with self.connect() as conn:
            row=conn.execute('SELECT data FROM campaigns WHERE id=?',(campaign_id,)).fetchone()
        if not row:
            raise ValueError('Campaign not found.')
        return json.loads(row['data'])

    def save(self,campaign, preserve_controls=True):
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current=conn.execute('SELECT data FROM campaigns WHERE id=?',(campaign['id'],)).fetchone()
            if current:
                current=json.loads(current['data'])
                for control in ('defer_delivery_review','faster_batches'):
                    if current.get(control):
                        campaign[control]=True
                if preserve_controls and current['state'] in ('paused','canceled'):
                    campaign.update(state=current['state'],notice=current['notice'])
            conn.execute('UPDATE campaigns SET data=? WHERE id=?',(json.dumps(campaign),campaign['id']))

    def counts(self,campaign_id):
        with self.connect() as conn:
            return {r['status']:r['n'] for r in conn.execute('SELECT status,count(*) n FROM messages WHERE campaign=? GROUP BY status',(campaign_id,))}

    def contract_digest(self,campaign):
        with self.connect() as conn:
            phones=[r['phone'] for r in conn.execute('SELECT phone FROM messages WHERE campaign=? ORDER BY phone',(campaign['id'],))]
        options={k:v for k,v in campaign['options'].items() if k!='pilot_passed'}
        identity={'id':campaign['id'],'text':campaign['text'],'snapshot_digest':campaign['snapshot']['digest'],'recipients':phones,'options':options}
        return hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()

    def public(self,campaign):
        safe={k:v for k,v in campaign.items() if k not in ('active_batch','phones')}
        safe['counts']=self.counts(campaign['id'])
        safe['live_sending_enabled']=live_enabled()
        safe['can_defer_delivery_review']=self.can_defer_delivery_review(campaign)
        safe['can_speed_up']=self.can_speed_up(campaign)
        planned=Decimal(campaign['options']['segment_allowance_usd'])*campaign['segments']*campaign['selected_recipients']
        safe['planned_cost_allowance_usd']=str(planned)
        safe['budget_covers_selected']=Decimal(campaign['options']['budget_usd']) >= planned
        return safe

    def list(self):
        with self.connect() as conn:
            rows=conn.execute('SELECT data FROM campaigns ORDER BY created_at DESC LIMIT 50').fetchall()
        return [self.public(json.loads(r['data'])) for r in rows]

    def create(self,data,snapshot=None,*,sandbox=False):
        snapshot=snapshot or load(data.get('snapshot_id'))
        text=data.get('text','')
        segments=segment_info(text)['segments']
        if not text.strip() or not 1 <= segments <= 12 or not has_stop_instruction(text) or not identifies_brand(text):
            raise ValueError('Review the sender name, STOP instruction and message length.')
        if now_utc()-datetime.fromisoformat(snapshot['created_at']) > timedelta(hours=24):
            raise ValueError('Run a fresh audience check before preparing launch review.')
        options=settings(data)
        recipients=snapshot['recipients'][:options['recipient_limit']]
        if not recipients:
            raise ValueError('This snapshot has no usable U.S. recipients without active Bird opt-outs.')
        if sandbox and not {r['phone'] for r in recipients} <= SANDBOX:
            raise ValueError('Internal API simulations may use only the fixed documented Bird test destinations.')
        campaign={'id':'campaign_'+secrets.token_hex(8),'name':str(data.get('name','Untitled campaign'))[:100],'text':text,'segments':segments,'created_at':iso(now_utc()),'state':'ready','snapshot':public(snapshot),'selected_recipients':len(recipients),'consent_review_required':sum(r['requires_consent_review'] for r in recipients),'options':options,'approval':None,'active_batch':None,'next_action_at':None,'notice':'Prepared for review. Not approved, queued or scheduled.','send_count':0,'reserved_usd':'0','observed_cost_usd':'0','unpriced_messages':0}
        identity={'id':campaign['id'],'text':text,'snapshot_digest':snapshot['digest'],'recipients':sorted(r['phone'] for r in recipients),'options':{k:v for k,v in options.items() if k!='pilot_passed'}}
        campaign['review_digest']=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
        campaign['review_contract_version']=2
        campaign['sandbox_test']=sandbox
        with self.connect() as conn:
            conn.execute('INSERT INTO campaigns VALUES(?,?,?)',(campaign['id'],campaign['created_at'],json.dumps(campaign)))
            conn.executemany('INSERT INTO messages(campaign,phone) VALUES(?,?)',[(campaign['id'],r['phone']) for r in recipients])
        return self.public(campaign)

    def approve(self,campaign_id,data,*,require_live=True):
        with LOCK:
            campaign=self.get(campaign_id)
            if campaign['state'] != 'ready' or data.get('review_digest') != campaign['review_digest']:
                raise ValueError('Reopen the current launch review; its contents changed or it is already queued.')
            if campaign.get('review_contract_version')!=2 or self.contract_digest(campaign)!=campaign['review_digest']:
                raise ValueError('This review changed or uses an older approval format. Prepare a new launch review.')
            if not all(data.get(x) is True for x in ('confirm_recipients','confirm_message','confirm_cost_allowance')):
                raise ValueError('Confirm the recipients, message and cost allowance.')
            if campaign['consent_review_required'] and data.get('confirm_review_history') is not True:
                raise ValueError('The selected source-history review records need explicit current-consent confirmation.')
            if data.get('confirmation') != 'SEND '+campaign_id:
                raise ValueError('Type the exact release confirmation shown in launch review.')
            if require_live and not live_enabled():
                raise ValueError('Sending is disabled in the connection settings.')
            if require_live and data.get('confirm_wallet') is not True:
                raise ValueError('Confirm that your Bird balance can fund this broadcast.')
            planned=Decimal(campaign['options']['segment_allowance_usd'])*campaign['segments']*campaign['selected_recipients']
            if Decimal(campaign['options']['budget_usd']) < planned and data.get('confirm_partial_budget') is not True:
                raise ValueError(f'The selected recipients need ${planned:.2f} at your planning allowance. Increase the budget, reduce the recipient limit, or explicitly approve a partial broadcast.')
            if now_utc() >= datetime.fromisoformat(campaign['options']['stop_at']):
                raise ValueError('This launch review expired. Prepare a new review.')
            campaign['approval']={'reference':str(data.get('approval_reference','Owner approved in local launch review'))[:300],'approved_at':iso(now_utc()),'review_digest':campaign['review_digest'],'consent_assertion':'The operator confirmed permission for the exact reviewed recipient snapshot; no provider consent records were changed.','review_history_acknowledged':data.get('confirm_review_history') is True}
            if campaign.get('sandbox_test'):
                campaign['approval']['consent_assertion']='Owner authorized only the three fixed Bird simulated destinations. No customer recipient or subscription changes.'
            campaign.update(state='scheduled',notice='Approved and queued. The pilot starts automatically within the reviewed schedule and sending hours.')
            self.save(campaign)
            return self.public(campaign)

    def action(self,campaign_id,action,data=None):
        if action=='speed_up':
            with LOCK:
                campaign=self.get(campaign_id)
                if not live_enabled() or not self.can_speed_up(campaign):
                    raise ValueError('Faster batches are available for running broadcasts with delivery review deferred.')
                campaign['faster_batches']=True
                self.save(campaign)
                return self.public(campaign)
        if action=='defer_delivery_review':
            with LOCK:
                campaign=self.get(campaign_id)
                failure_hold=campaign['state']=='needs_review' and campaign['notice']==FAILURE_REVIEW_NOTICE
                if not live_enabled() or not self.can_defer_delivery_review(campaign):
                    raise ValueError('Delivery review can only be deferred for an approved broadcast after its pilot.')
                campaign['defer_delivery_review']=True
                if failure_hold:
                    campaign['state']='scheduled'
                campaign['notice']='Delivery results will be reviewed after sending. Existing launch limits still apply.'
                self.save(campaign)
                return self.public(campaign)
        # Controls must stay responsive while another thread is reading Bird.
        campaign=self.get(campaign_id)
        data=data or {}
        if action=='pause' and campaign['state'] in ACTIVE:
            campaign.update(state='paused',notice='Paused. Already submitted messages cannot be recalled.')
        elif action=='resume' and campaign['state'] in ('paused','pilot_review'):
            if not live_enabled():
                raise ValueError('Customer sending is locked.')
            if campaign['state']=='pilot_review':
                campaign['options']['pilot_passed']=True
            campaign.update(state='scheduled',notice='Resumed within the original approved recipient, content and cost limits.')
        elif action=='resume_reviewed' and campaign['state']=='needs_review' and not campaign.get('active_batch'):
            if not live_enabled() or data.get('confirm_failures') is not True:
                raise ValueError('Confirm you reviewed the delivery failures before continuing.')
            if Decimal(campaign['observed_cost_usd']) > Decimal(campaign['reserved_usd']):
                raise ValueError('Charges exceed the planning allowance. Prepare a revised cost review before releasing more.')
            counts=self.counts(campaign_id)
            campaign['reviewed_failure_count']=sum(counts.get(k,0) for k in ('failed','undelivered','expired','rejected'))
            campaign['last_failure_review_at']=iso(now_utc())
            campaign.update(state='scheduled',notice='Delivery failures reviewed by the operator. Continuing within the original approved limits.')
        elif action=='cancel' and campaign['state'] not in ('completed','canceled'):
            campaign.update(state='canceled',notice='Unsubmitted work canceled. Submitted messages remain in delivery reporting.')
            with self.connect() as conn:
                conn.execute("UPDATE messages SET status='canceled' WHERE campaign=? AND status='pending'",(campaign_id,))
        else:
            raise ValueError('That action is not available in the current state.')
        self.save(campaign,preserve_controls=False)
        return self.public(campaign)

    @staticmethod
    def can_speed_up(campaign):
        return bool(campaign['state'] in ACTIVE and campaign['approval']
                    and campaign.get('defer_delivery_review') and campaign['options']['pilot_passed']
                    and not campaign.get('sandbox_test') and not campaign.get('faster_batches'))

    @staticmethod
    def can_defer_delivery_review(campaign):
        failure_hold=campaign['state']=='needs_review' and campaign['notice']==FAILURE_REVIEW_NOTICE
        return bool(campaign['approval'] and campaign['options']['pilot_passed']
                    and not campaign.get('sandbox_test') and not campaign.get('active_batch')
                    and not campaign.get('defer_delivery_review')
                    and (campaign['state'] in ACTIVE or failure_hold))

    def report(self,campaign_id,client=None,*,complete=True):
        client=client or client_from_config()
        campaign=self.get(campaign_id)
        with self.connect() as conn:
            rows=conn.execute('SELECT phone,message_id,status,result FROM messages WHERE campaign=? AND message_id IS NOT NULL',(campaign_id,)).fetchall()
        known={r['message_id']:r for r in rows}
        if complete and rows and hasattr(client,'pages'):
            # Paginated full reconciliation is O(pages), not one HTTP request per
            # historical message on every worker tick.
            results=client.pages('/v1/sms/messages',{'reference':campaign_id,'direction':'outbound'})
        else:
            settled_statuses=TERMINAL|{'sent'} if campaign.get('defer_delivery_review') else TERMINAL
            targets=rows if complete else [r for r in rows if r['status'] not in settled_statuses or (json.loads(r['result'] or '{}').get('cost') or {}).get('amount') is None]
            if targets and campaign.get('faster_batches') and hasattr(client,'pages'):
                # Most unresolved records belong to the most recent batch. Use
                # the bulk list first, then look up any missing records directly.
                unresolved={r['message_id'] for r in targets}
                batch_results=[]
                recent=client.pages('/v1/sms/messages',{'reference':campaign_id,'direction':'outbound'})
                for result in islice(recent,200):
                    message_id=result.get('id')
                    if message_id in unresolved:
                        unresolved.remove(message_id)
                        batch_results.append(result)
                        if not unresolved:
                            break
                batch_results.extend(client.read('/v1/sms/messages/'+message_id) for message_id in sorted(unresolved))
                results=batch_results
            else:
                results=(client.read('/v1/sms/messages/'+r['message_id']) for r in targets)
        for result in results:
            row=known.get(result.get('id'))
            if row is None:
                continue
            if result.get('id') != row['message_id']:
                raise NeedsReconciliation('Unexpected message record. Reporting stopped.')
            status=result.get('status','unknown')
            allowed={'id','status','segments','cost','last_error','created_at','sent_at','delivered_at'}
            safe={k:v for k,v in result.items() if k in allowed}
            with self.connect() as conn:
                conn.execute('UPDATE messages SET status=?,result=? WHERE campaign=? AND phone=?',(status,json.dumps(safe),campaign_id,row['phone']))
        campaign=self.get(campaign_id)
        total,unpriced=Decimal('0'),0
        with self.connect() as conn:
            for row in conn.execute('SELECT result FROM messages WHERE campaign=? AND message_id IS NOT NULL',(campaign_id,)):
                result=json.loads(row['result'] or '{}');cost=result.get('cost') or {}
                amount=cost.get('amount')
                if amount is None:
                    unpriced+=1
                elif cost.get('currency_code') not in (None,'USD'):
                    raise NeedsReconciliation('A message cost is not in USD. Review before further release.')
                else:
                    total+=Decimal(str(amount))
        campaign.update(observed_cost_usd=str(total),unpriced_messages=unpriced,last_report_at=iso(now_utc()))
        self.save(campaign)
        return self.public(campaign)

    def reconcile(self,campaign_id,client=None):
        client=client or client_from_config()
        campaign=self.get(campaign_id)
        if not campaign.get('active_batch'):
            return self.report(campaign_id,client)
        found={}
        for result in client.pages('/v1/sms/messages',{'reference':campaign_id,'direction':'outbound'}):
            phone=result.get('to')
            if phone not in campaign['active_batch'] or result.get('from') != SENDER or result.get('text')!=campaign['text']:
                continue
            if phone in found:
                raise NeedsReconciliation('Multiple matching messages exist for one recipient. No retry is permitted.')
            found[phone]=result
        if set(found)!=set(campaign['active_batch']):
            campaign.update(state='needs_review',notice=f'Found {len(found)} of {len(campaign["active_batch"])} expected message records. Missing outcomes remain unresolved; nothing was resent.')
            self.save(campaign)
            return self.public(campaign)
        with self.connect() as conn:
            for phone,result in found.items():
                safe={k:v for k,v in result.items() if k in {'id','status','segments','cost','last_error','created_at','sent_at','delivered_at'}}
                conn.execute('UPDATE messages SET status=?,message_id=?,result=? WHERE campaign=? AND phone=?',(result['status'],result['id'],json.dumps(safe),campaign_id,phone))
            count=conn.execute('SELECT count(*) FROM messages WHERE campaign=? AND message_id IS NOT NULL',(campaign_id,)).fetchone()[0]
        campaign.update(state='paused',active_batch=None,send_count=count,reserved_usd=str(max(Decimal(campaign['reserved_usd']),Decimal(campaign['options']['segment_allowance_usd'])*campaign['segments']*count)),notice='Submission records reconciled without resending. Review the report before resuming.')
        self.save(campaign)
        return self.report(campaign_id,client)

    def tick(self,campaign_id,client,*,at=None):
        at=at or now_utc()
        with LOCK:
            campaign=self.get(campaign_id)
            if campaign['state'] not in ACTIVE or not client.enable_send:
                return self.public(campaign)
            if not campaign['approval'] or campaign['approval']['review_digest'] != campaign['review_digest']:
                campaign.update(state='needs_review',notice='Release approval does not match this campaign.')
                self.save(campaign);return self.public(campaign)
            if campaign.get('review_contract_version')==2 and self.contract_digest(campaign)!=campaign['review_digest']:
                campaign.update(state='needs_review',notice='The message, recipient list or launch limits changed after approval. Nothing further will be released.')
                self.save(campaign);return self.public(campaign)
            if at >= datetime.fromisoformat(campaign['options']['stop_at']):
                campaign.update(state='expired',notice='The approved execution window ended. Unsubmitted work was not sent.')
                self.save(campaign);return self.public(campaign)
            if campaign.get('faster_batches') and at.timestamp() < (campaign['next_action_at'] or 0):
                return self.public(campaign)
            # Reporting is intentionally separate from dispatch, so it remains
            # available even when a campaign is paused or canceled.
            if campaign['send_count']:
                self.report(campaign_id,client,complete=False)
                campaign=self.get(campaign_id)
            counts=self.counts(campaign_id)
            defer_delivery_review=campaign.get('defer_delivery_review')
            settled_statuses=TERMINAL|{'sent'} if defer_delivery_review else TERMINAL
            pending_delivery=sum(v for k,v in counts.items() if k not in settled_statuses|{'pending','blocked','reserved'})
            if pending_delivery:
                campaign.update(state='waiting_delivery',notice='Waiting for the current group’s delivery results before releasing more.')
                self.save(campaign);return self.public(campaign)
            if campaign['unpriced_messages']:
                campaign.update(state='waiting_delivery',notice='Waiting for Bird to price the submitted group before more work is released.')
                self.save(campaign);return self.public(campaign)
            if Decimal(campaign['observed_cost_usd']) > Decimal(campaign['reserved_usd']):
                campaign.update(state='needs_review',notice='Observed charges exceed the planning allowance. No more messages will be released.')
                self.save(campaign);return self.public(campaign)
            failures=sum(counts.get(k,0) for k in ('failed','undelivered','expired','rejected'))
            if not defer_delivery_review and campaign['send_count'] >= 20 and failures / campaign['send_count'] > .05 and failures>campaign.get('reviewed_failure_count',0):
                campaign.update(state='needs_review',notice=FAILURE_REVIEW_NOTICE)
                self.save(campaign);return self.public(campaign)
            if not counts.get('pending',0) and not campaign['active_batch']:
                notice='All batches submitted. Refresh the delivery report for final delivery results and charges.' if defer_delivery_review else 'All reviewed work finished. Refresh reporting later for any late cost updates.'
                campaign.update(state='completed',notice=notice)
                self.save(campaign);return self.public(campaign)
            if campaign['send_count'] >= campaign['options']['pilot_limit'] and not campaign['options']['pilot_passed']:
                campaign.update(state='pilot_review',notice='Pilot complete. Review delivery, replies and costs before resuming the rest.')
                self.save(campaign);return self.public(campaign)
            if at < datetime.fromisoformat(campaign['options']['start_at']):
                return self.public(campaign)
            if not sending_open(campaign,at):
                campaign.update(notice='Waiting for the next permitted sending window.')
                self.save(campaign);return self.public(campaign)
            if campaign.get('next_action_at') and at.timestamp() < campaign['next_action_at']:
                return self.public(campaign)
            blocked=client.blocked_numbers()
            with self.connect() as conn:
                conn.executemany("UPDATE messages SET status='blocked' WHERE campaign=? AND phone=? AND status='pending'",[(campaign_id,p) for p in blocked])
                pending=[r['phone'] for r in conn.execute("SELECT phone FROM messages WHERE campaign=? AND status='pending' ORDER BY phone",(campaign_id,))]
            weekend_holds=campaign['options'].get('weekend_hold_area_codes',[])
            if weekend_holds and at.astimezone(CENTRAL).weekday()>=5:
                eligible=[p for p in pending if p[2:5] not in weekend_holds]
                if pending and not eligible:
                    local=at.astimezone(CENTRAL)
                    monday=(local+timedelta(days=7-local.weekday())).replace(hour=14,minute=0,second=0,microsecond=0)
                    campaign.update(state='scheduled',next_action_at=monday.timestamp(),notice='Remaining recipients are scheduled for the Monday sending window.')
                    self.save(campaign);return self.public(campaign)
                pending=eligible
                if any(p[2:5] in weekend_holds for p in (campaign['active_batch'] or [])):
                    return self.public(campaign)
            phones=campaign['active_batch']
            if not phones:
                remaining_pilot=campaign['options']['pilot_limit']-campaign['send_count'] if not campaign['options']['pilot_passed'] else 100
                allowance=Decimal(campaign['options']['segment_allowance_usd'])*campaign['segments']
                budget_left=Decimal(campaign['options']['budget_usd'])-Decimal(campaign['reserved_usd'])
                capacity=int(budget_left//allowance)
                count=min(100,remaining_pilot,capacity,len(pending))
                if count<=0:
                    campaign.update(state='budget_reached' if pending else 'completed',notice='No further recipients fit within the reviewed cost allowance.' if pending else 'All remaining recipients were excluded by current opt-outs.')
                    self.save(campaign);return self.public(campaign)
                phones=pending[:count]
                campaign['active_batch']=phones
                self.save(campaign)
            if set(phones)&blocked:
                campaign.update(state='needs_review',notice='An active batch changed due to a new opt-out. Reconcile it before resuming.')
                self.save(campaign);return self.public(campaign)
            release=Release(campaign_id,campaign['text'],tuple(phones),frozenset(phones),frozenset(phones),campaign['segments'],campaign['approval']['reference'])
            if self.get(campaign_id)['state'] not in ACTIVE:
                return self.public(self.get(campaign_id))
            ledger=DispatchLedger(self.path.with_name('dispatch.sqlite3'))
            try:
                ids=ledger.dispatch(client,release)
            except BirdError as exc:
                if exc.status==429:
                    campaign.update(state='scheduled',next_action_at=at.timestamp()+max(60,exc.retry_after),notice='Bird rate limit reached. Waiting for Retry-After before the same batch is retried.')
                else:
                    campaign.update(state='needs_review',notice=str(exc))
                self.save(campaign);return self.public(campaign)
            except Exception:
                campaign.update(state='needs_review',notice='Submission outcome is uncertain. Reconcile Bird records; this group will not be automatically resent.')
                self.save(campaign);return self.public(campaign)
            finally:
                ledger.conn.close()
            with self.connect() as conn:
                conn.executemany("UPDATE messages SET status='accepted',message_id=? WHERE campaign=? AND phone=?",[(mid,campaign_id,p) for mid,p in zip(ids,phones)])
            next_batch=at.timestamp()+campaign['options']['batch_gap_seconds']
            if campaign.get('faster_batches'):
                next_batch=getattr(client,'submit_started_at',at.timestamp())+FASTER_BATCH_GAP_SECONDS
            campaign.update(state='running',active_batch=None,send_count=campaign['send_count']+len(phones),reserved_usd=str(Decimal(campaign['reserved_usd'])+Decimal(campaign['options']['segment_allowance_usd'])*campaign['segments']*len(phones)),next_action_at=max(next_batch,getattr(client,'next_submit_at',0)),notice='Group accepted by Bird. Delivery is pending.')
            self.save(campaign)
            return self.public(campaign)


def worker(stop_event):
    store=Store()
    lock_path=store.path.with_name('worker.lock')
    with lock_path.open('a+') as lock:
        lock_path.chmod(0o600)
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        poll_seconds=5
        client=None
        while not stop_event.wait(poll_seconds):
            poll_seconds=15
            try:
                config = load_config()
            except (OSError, ValueError):
                continue
            if config.get('enable_send') is not True:
                continue
            if client is None or active_key!=config['api_key']:
                active_key=config['api_key']
                client=BirdClient(active_key,allow_network=True,enable_send=True)
            for campaign in store.list():
                if campaign['state'] in ACTIVE:
                    if campaign.get('faster_batches') and sending_open(campaign,now_utc()):
                        poll_seconds=1
                    try:
                        store.tick(campaign['id'],client)
                    except Exception as error:
                        with LOCK:
                            current=store.get(campaign['id'])
                            if current['state'] not in ACTIVE:
                                continue
                            transient=(isinstance(error,(ConnectionError,Timeout))
                                       or isinstance(error,BirdError) and (error.status==429 or 500 <= error.status < 600))
                            if transient and not current.get('active_batch'):
                                retry_at=max(time.time()+max(15,getattr(error,'retry_after',0)),current['next_action_at'] or 0)
                                current.update(state='waiting_delivery',next_action_at=retry_at,notice='Bird status checks are temporarily unavailable. The queue will retry the checks before releasing the next batch.')
                            else:
                                current.update(state='needs_review',notice='Worker stopped this campaign after an unexpected result. No automatic replay will occur.')
                            LOGGER.warning('Campaign check failed: %s (HTTP %s)',type(error).__name__,getattr(error,'status','unavailable'))
                            store.save(current)
